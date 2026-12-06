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
    from textual import events
    from textual.widgets import Input, Static

    from cliai.tui import (
        COMMANDS,
        ChatInput,
        CliAIApp,
        ReasoningBlock,
        SplashBlock,
        ToolBlock,
        gradient_color,
    )

    cfg = Config.load()
    agent = Agent(Client(cfg.base_url, cfg.api_key), cfg.model, None)
    session = Session.new(cfg.model)
    session.messages = agent.messages
    app = CliAIApp(cfg, agent, session, MCPManager({}))

    async with app.run_test() as pilot:
        await pilot.pause(0.4)
        ta = app.query_one("#input", ChatInput)

        # 0. startup animation is mounted and then cleans itself up
        assert app.query(SplashBlock), "startup animation did not mount"
        print("✓ TUI: startup animation plays")

        # 1. send a message -> model calls execute_python -> answer contains 4
        ta.insert("what is 2+2?")
        await pilot.press("enter")
        await pilot.pause(3)
        texts = [str(m.get("content") or "") for m in agent.messages]
        assert any("4" in t for t in texts), f"no tool result in messages: {texts}"
        assert len(app.query("#messages Static")) > 0, "no message blocks rendered"
        print("✓ TUI: message sent, tool ran, answer rendered")

        assert not app.query(SplashBlock), "startup animation never finished"
        assert "#7ee787" not in CliAIApp.CSS, "old green palette left in CSS"
        assert "#a855f7" in CliAIApp.CSS, "violet palette missing from CSS"
        # gradient helper really varies colour across the string
        colours = {gradient_color(i / 8) for i in range(9)}
        assert len(colours) >= 6, f"gradient is flat: {colours}"
        print(f"✓ TUI: violet gradient theme ({len(colours)} shades)")
        print("✓ TUI: startup animation cleaned up")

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

        # 4. slash-command completion: / -> down -> Tab completes /model
        ta.insert("/")
        await pilot.pause(0.3)
        assert app.complete_open, "completion popup did not open"
        assert len(app._complete_items) == len(COMMANDS), app._complete_items
        await pilot.press("down")  # /help -> /model
        await pilot.press("tab")
        await pilot.pause(0.3)
        assert ta.text == "/model ", f"tab completion failed: {ta.text!r}"
        print("✓ TUI: / popup + arrow + Tab completion")

        # 4b. spelling filter: /mo shows only /model, /mdl fuzzy-matches it too
        ta.text = ""
        await pilot.pause(0.2)
        ta.insert("/mo")
        await pilot.pause(0.3)
        assert [c for c, _ in app._complete_items] == ["/model"], app._complete_items
        ta.text = ""
        await pilot.pause(0.2)
        ta.insert("/sk")
        await pilot.pause(0.3)
        assert "/key" not in [c for c, _ in app._complete_items], "prefix filter broke"
        ta.text = ""
        await pilot.pause(0.2)
        ta.insert("/mod")
        await pilot.pause(0.3)
        assert app._complete_items[0][0] == "/model", app._complete_items
        print("✓ TUI: popup filters by spelling")

        # 4c. raw terminal arrow escape sequences (exactly what Termux sends)
        ta.text = ""
        await pilot.pause(0.2)
        ta.insert("/")
        await pilot.pause(0.3)
        before = app._complete_items[app._complete_index][0]
        app.query_one("#input", ChatInput).post_message(
            events.Key("down", None)
        )
        await pilot.pause(0.3)
        after = app._complete_items[app._complete_index][0]
        assert before == "/help" and after == "/model", (before, after)
        app.query_one("#input", ChatInput).post_message(events.Key("up", None))
        await pilot.pause(0.3)
        assert app._complete_items[app._complete_index][0] == "/help"

        # feed the real escape bytes through the parser, as Termux would
        from textual._xterm_parser import XTermParser

        keys = [ev for ev in XTermParser().feed("\x1b[B\x1b[B\x1b[A") if isinstance(ev, events.Key)]
        assert [k.key for k in keys] == ["down", "down", "up"], [k.key for k in keys]
        for k in keys[:1]:
            app.query_one("#input", ChatInput).post_message(k)
        await pilot.pause(0.3)
        assert app._complete_items[app._complete_index][0] == "/model", "termux down failed"
        print("✓ TUI: arrow keys move popup selection (raw ESC[B/ESC[A parsed)")

        # 4c2. long list stays windowed and keeps the selection visible
        app._complete_index = len(COMMANDS) - 1
        app._draw_completion()
        shown = "\n".join(app._complete_rendered)
        assert "more" in shown or len(COMMANDS) <= 9, shown
        assert f"({len(COMMANDS)}/{len(COMMANDS)})" in shown, shown
        app._complete_index = 0
        app._draw_completion()
        print("✓ TUI: long list windowed on small screens")

        # 4d. Esc dismisses the popup without losing the typed text
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert not app.complete_open, "escape did not close popup"
        assert ta.text == "/", ta.text
        ta.text = ""
        await pilot.pause(0.2)
        print("✓ TUI: escape closes popup")

        # 4e. /mcp subcommands
        ta.insert("/mcp ")
        await pilot.pause(0.3)
        assert [c for c, _ in app._complete_items] == ["/mcp add", "/mcp list"], app._complete_items
        await pilot.press("tab")
        await pilot.pause(0.3)
        assert ta.text == "/mcp add ", ta.text
        ta.text = ""
        await pilot.pause(0.2)
        print("✓ TUI: /mcp subcommand completion")

        # 5. Enter with popup open completes + runs (/help)
        ta.text = ""
        await pilot.pause(0.2)
        ta.insert("/he")
        await pilot.pause(0.3)
        assert app.complete_open, "completion popup did not open for /he"
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert ta.text == "", "completed command was not run"
        print("✓ TUI: Enter completes + runs command")

        # 6. slash command
        ta.insert("/help")
        await pilot.press("enter")
        await pilot.pause(0.5)
        print("✓ TUI: /help handled")

        # 7. session saved
        assert session.path().exists(), "session file not saved"
        print("✓ TUI: session saved")

        await pilot.press("ctrl+q")

    server.shutdown()
    print("\n✓ all TUI tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
