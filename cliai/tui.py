"""OpenCode-style full-screen TUI (Textual).

Layout: header · scrollable messages · input box · status bar.
Enter sends, Shift+Enter newline, Ctrl+C interrupts, Ctrl+Q quits.
While the model works you see a spinner, its reasoning (if it sends any),
and exactly which tool is running with what code.
"""

from __future__ import annotations

import asyncio
import json

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Markdown, Static, TextArea

from .agent import Agent
from .client import Client
from .config import Config
from .mcp_client import MCPManager
from .session import Session

HELP_TEXT = """\
commands
  /help        show this
  /model       list models        /model <name>  switch
  /new         start a new session
  /continue    resume the last session
  /sessions    list saved sessions
  /mcp         show MCP servers and tools
  /tools       list tools the model can call
  /key         change the API key
  /clear       clear the screen
  /exit        quit

tips
  !<command>   run a shell command directly
  Enter        send · Shift+Enter newline · Ctrl+C stop · Ctrl+Q quit
"""


class ChatInput(TextArea):
    """Multiline input where Enter sends (Shift+Enter = newline)."""

    BINDINGS = [Binding("enter", "submit", "Send", priority=True)]

    def action_submit(self) -> None:
        self.app.submit_input()


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _tool_detail(name: str, arguments: str) -> str:
    """Human-readable preview of what a tool call is about to do."""
    try:
        args = json.loads(arguments) if arguments else {}
    except ValueError:
        return (arguments or "").replace("\n", " ")[:100]
    if name == "execute_python" and args.get("code"):
        lines = str(args["code"]).splitlines()
        shown = "\n".join(lines[:6])
        return shown + (f"\n… ({len(lines) - 6} more lines)" if len(lines) > 6 else "")
    if name == "execute_bash" and args.get("command"):
        return str(args["command"])[:200]
    return json.dumps(args)[:100] if args else ""


class UserBlock(Static):
    def __init__(self, text: str):
        super().__init__(f"› {text}")
        self.add_class("user")


class ReasoningBlock(Vertical):
    """The model's chain of thought, streamed live in dim text."""

    def __init__(self):
        super().__init__()
        self._text = ""
        self._body = Static("")
        self.add_class("reasoning")

    def compose(self) -> ComposeResult:
        yield Static("thinking", classes="reasoning-label")
        yield self._body

    def append(self, text: str) -> None:
        self._text += text
        self._body.update(self._text)


class ToolBlock(Static):
    """Shows a tool call: spinner while running, then code + result."""

    def __init__(self, name: str, arguments: str = ""):
        self._tool_name = name
        self._detail = _tool_detail(name, arguments)
        self._frame = 0
        self._running = True
        super().__init__(self._render_text())
        self.add_class("tool")

    def _render_text(self) -> str:
        if self._running:
            return f"{SPINNER[self._frame]} running {self._tool_name}…"
        head = f"→ {self._tool_name}"
        return head + (f"\n{self._detail}" if self._detail else "")

    def tick(self) -> None:
        if self._running:
            self._frame = (self._frame + 1) % len(SPINNER)
            self.update(self._render_text())

    def set_result(self, result: str) -> None:
        self._running = False
        lines = result.splitlines()
        shown = "\n".join(lines[:10])
        if len(lines) > 10:
            shown += f"\n… ({len(lines) - 10} more lines)"
        self.update(f"{self._render_text()}\n{shown}")


class AssistantBlock(Vertical):
    """Streams plain text, then swaps in rendered Markdown when done."""

    def __init__(self):
        super().__init__()
        self._text = ""
        self._body = Static("")

    def compose(self) -> ComposeResult:
        yield self._body

    def append(self, text: str) -> None:
        self._text += text
        self._body.update(self._text)

    async def finish(self) -> None:
        if not self._text.strip():
            self._body.remove()
            return
        try:
            await self.mount(Markdown(self._text), before=self._body)
            self._body.remove()
        except Exception:  # noqa: BLE001
            pass  # keep the plain-text version


class CliAIApp(App):
    TITLE = "CliAI"
    CSS = """
    Screen { layout: vertical; background: #0c0c0c; color: #e8e8e8; }
    #header { height: 1; padding: 0 2; }
    #logo { width: auto; color: #7ee787; text-style: bold; }
    #headinfo { width: 1fr; text-align: right; color: #8b949e; }
    #messages { height: 1fr; padding: 1 2; }
    #input { height: 5; border: solid #2d333b; margin: 0 2; padding: 0 1; background: #111111; }
    #statusbar { height: 1; padding: 0 2; color: #8b949e; }
    .user { color: #ffffff; text-style: bold; margin: 1 0 0 0; }
    .tool { color: #8b949e; margin: 1 0 0 2; }
    .info { color: #c9d1d9; margin: 1 0 0 0; }
    .error { color: #ff7b72; margin: 1 0 0 0; }
    """
    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+c", "interrupt", "Interrupt"),
    ]

    def __init__(self, cfg: Config, agent: Agent, session: Session, mcp: MCPManager):
        super().__init__()
        self.cfg = cfg
        self.agent = agent
        self.session = session
        self.mcp = mcp
        self._busy = False
        self._worker = None
        self._awaiting_key = False
        self._tool_block: ToolBlock | None = None
        self._spinners: list[ToolBlock] = []
        self._frame = 0

    # ---------- layout ----------

    def compose(self) -> ComposeResult:
        yield Horizontal(Static("CliAI", id="logo"), Static("", id="headinfo"), id="header")
        yield VerticalScroll(id="messages")
        yield ChatInput(id="input", soft_wrap=True)
        yield Static("", id="statusbar")

    async def on_mount(self) -> None:
        self.query_one("#input", ChatInput).focus()
        self.set_interval(0.08, self._tick)
        self._refresh_chrome()
        await self._render_history()
        if not self.session.messages or len(self.session.messages) <= 1:
            await self._welcome()
        self._scroll()

    def _tick(self) -> None:
        """Advance the spinner animation (status bar + running tools)."""
        self._frame = (self._frame + 1) % len(SPINNER)
        for block in self._spinners:
            block.tick()
        if self._busy:
            self.query_one("#statusbar", Static).update(
                f"{SPINNER[self._frame]} thinking…  ·  {self._status_text()}"
            )

    # ---------- helpers ----------

    def _messages(self) -> VerticalScroll:
        return self.query_one("#messages", VerticalScroll)

    def _scroll(self) -> None:
        self._messages().scroll_end(animate=False)

    def _status_text(self) -> str:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "none"
        return (
            f"{self.agent.model} · session {self.session.id} · mcp: {mcp} · "
            "Enter send · Shift+Enter newline · Ctrl+C stop · Ctrl+Q quit"
        )

    def _refresh_chrome(self) -> None:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "no mcp"
        self.query_one("#headinfo", Static).update(f"{self.agent.model} · {mcp}")
        self.query_one("#statusbar", Static).update(self._status_text())

    async def _info(self, text: str, cls: str = "info") -> None:
        w = Static(text)
        w.add_class(cls)
        await self._messages().mount(w)
        self._scroll()

    async def _welcome(self) -> None:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "none"
        await self._info(
            f"CliAI — minimalist AI in your terminal\n\n"
            f"  model    {self.agent.model}\n"
            f"  mcp      {mcp} ({len(self.mcp.openai_tools())} tools)\n"
            f"  session  {self.session.id}\n\n"
            "  /help for commands · !<cmd> runs a shell command"
        )

    async def _render_history(self) -> None:
        for m in self.session.messages:
            role = m.get("role")
            if role == "system":
                continue
            if role == "user" and m.get("content"):
                await self._messages().mount(UserBlock(str(m["content"])))
            elif role == "assistant":
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    await self._messages().mount(ToolBlock(fn.get("name", "?"), fn.get("arguments", "")))
                if m.get("content"):
                    block = AssistantBlock()
                    await self._messages().mount(block)
                    block.append(str(m["content"]))
                    await block.finish()
            elif role == "tool":
                w = Static(str(m.get("content", ""))[:2000])
                w.add_class("tool")
                await self._messages().mount(w)

    # ---------- input ----------

    def submit_input(self) -> None:
        if self._busy:
            return
        ta = self.query_one("#input", ChatInput)
        text = ta.text.strip()
        if not text:
            return
        ta.clear()
        if self._awaiting_key:
            self._awaiting_key = False
            self._set_key(text)
            return
        if text.startswith("/"):
            self._slash(text)
            return
        if text.startswith("!"):
            self._run_local(text[1:].strip())
            return
        self._send(text)

    def _send(self, text: str) -> None:
        self._messages().mount(UserBlock(text))
        self._scroll()
        self._worker = self.run_agent(text)

    def _run_local(self, command: str) -> None:
        from . import tools

        self._messages().mount(ToolBlock("bash", command))
        self._worker = self._run_local_worker(command)

    @work
    async def _run_local_worker(self, command: str) -> None:
        from . import tools

        result = await asyncio.to_thread(tools.run_bash, command, 30)
        w = Static(result)
        w.add_class("tool")
        await self._messages().mount(w)
        self._scroll()

    # ---------- agent ----------

    @work
    async def run_agent(self, text: str) -> None:
        self._busy = True
        block = AssistantBlock()
        reasoning_block: ReasoningBlock | None = None
        await self._messages().mount(block)
        self._scroll()
        try:
            async for ev in self.agent.run(text):
                if ev.kind == "reasoning":
                    if reasoning_block is None:
                        reasoning_block = ReasoningBlock()
                        await self._messages().mount(reasoning_block, before=block)
                    reasoning_block.append(ev.text)
                elif ev.kind == "text":
                    block.append(ev.text)
                elif ev.kind == "tool_start":
                    self._tool_block = ToolBlock(ev.name, ev.arguments)
                    self._spinners.append(self._tool_block)
                    await self._messages().mount(self._tool_block)
                elif ev.kind == "tool_result":
                    if self._tool_block:
                        self._tool_block.set_result(ev.text)
                elif ev.kind == "error":
                    block.append(f"\n✗ {ev.text}")
                self._scroll()
        except asyncio.CancelledError:
            block.append("\n(interrupted)")
        finally:
            await block.finish()
            self._busy = False
            self._spinners.clear()
            self.session.messages = self.agent.messages
            self.session.save()
            self._refresh_chrome()
            self._scroll()

    def action_interrupt(self) -> None:
        if self._worker is not None and self._worker.is_running:
            self._worker.cancel()
        else:
            self.exit()

    # ---------- slash commands ----------

    def _slash(self, text: str) -> None:
        parts = text.split(maxsplit=1)
        name = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if name == "/help":
            self._worker = self._info_worker(HELP_TEXT)
        elif name == "/model":
            if arg:
                self.agent.model = arg
                self.cfg.model = arg
                self.cfg.save()
                self.session.model = arg
                self._refresh_chrome()
                self._worker = self._info_worker(f"model: {arg}")
            else:
                self._worker = self._fetch_models()
        elif name == "/new":
            self.agent.messages = self.agent.messages[:1]
            self.session = Session.new(self.cfg.model)
            self.session.messages = self.agent.messages
            self.session.save()
            self._messages().remove_children()
            self._refresh_chrome()
            self._worker = self._welcome_worker()
        elif name == "/continue":
            self._worker = self._continue_worker()
        elif name == "/sessions":
            all_s = Session.list_all()
            lines = [f"{s.created}  {s.id}  {s.model}" for s in all_s[:10]] or ["no saved sessions"]
            self._worker = self._info_worker("\n".join(lines))
        elif name == "/mcp":
            if not self.mcp.servers:
                self._worker = self._info_worker("no MCP servers configured — add ~/.cliai/mcp.json or ./mcp.json")
            else:
                lines = [f"● {s}" for s in self.mcp.connected]
                lines += [f"✗ {s}: {e}" for s, e in self.mcp.errors.items()]
                lines.append(f"{len(self.mcp.openai_tools())} tool(s) available")
                self._worker = self._info_worker("\n".join(lines))
        elif name == "/tools":
            self._worker = self._info_worker("\n".join(self.agent.tool_names()))
        elif name == "/clear":
            self._messages().remove_children()
        elif name == "/key":
            self._awaiting_key = True
            self._worker = self._info_worker("paste your new API key and press Enter (Esc to cancel)")
        elif name in ("/exit", "/quit"):
            self.exit()
        else:
            self._worker = self._info_worker(f"unknown command: {name} — /help for list", "error")

    @work
    async def _info_worker(self, text: str, cls: str = "info") -> None:
        await self._info(text, cls)

    @work
    async def _welcome_worker(self) -> None:
        await self._welcome()

    @work
    async def _continue_worker(self) -> None:
        last = Session.latest()
        if last is None:
            await self._info("no saved sessions", "error")
            return
        self.session = last
        self.agent.messages = last.messages
        self.agent.model = last.model or self.cfg.model
        self._messages().remove_children()
        await self._render_history()
        self._refresh_chrome()
        self._scroll()

    @work
    async def _fetch_models(self) -> None:
        client = Client(self.cfg.base_url, self.cfg.api_key)
        try:
            models = await client.list_models()
        except Exception as e:  # noqa: BLE001
            await self._info(f"✗ {e}", "error")
            return
        lines = [f"{'→' if m == self.agent.model else ' '} {m}" for m in models]
        await self._info("\n".join(lines) + "\n\nuse /model <name> to switch")

    @work
    async def _set_key(self, api_key: str) -> None:
        client = Client(self.cfg.base_url, api_key)
        try:
            await client.list_models()
        except Exception as e:  # noqa: BLE001
            await self._info(f"✗ {e}", "error")
            return
        self.cfg.api_key = api_key
        self.cfg.save()
        self.agent.client = client
        await self._info("✓ key updated")


async def run_tui(cfg: Config, agent: Agent, session: Session, mcp: MCPManager) -> None:
    await CliAIApp(cfg, agent, session, mcp).run_async()
