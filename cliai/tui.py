"""OpenCode-style full-screen TUI (Textual).

Layout: header · scrollable messages · input box · status bar.
Enter sends, Shift+Enter newline, Ctrl+C interrupts, Ctrl+Q quits.
While the model works you see a spinner, its reasoning (if it sends any),
and exactly which tool is running with what code.
"""

from __future__ import annotations

import asyncio
import json

from . import __version__

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Markdown, Static, TextArea

from .agent import Agent
from .client import Client
from .config import Config
from .mcp_client import MCPManager
from .session import Session

HELP_TEXT = """\
commands
  /help        show this
  /model       pick a model (menu)  /model <name>  switch directly
  /new         start a new session
  /continue    resume the last session
  /sessions    list saved sessions
  /mcp         MCP menu             /mcp add  add a server (URL + auth)
  /tools       list tools the model can call
  /key         change the API key
  /clear       clear the screen
  /exit        quit

tips
  / + type     autocomplete commands (↑↓ or Ctrl+N/P pick · Tab insert · Enter run)
  !<command>   run a shell command directly
  Enter        send · Shift+Enter newline · Ctrl+C stop · Ctrl+Q quit
"""


COMMANDS = [
    ("/help", "show commands"),
    ("/model", "pick a model"),
    ("/new", "new session"),
    ("/continue", "resume last session"),
    ("/sessions", "list sessions"),
    ("/mcp", "MCP menu / add server"),
    ("/mcp add", "add an MCP server"),
    ("/mcp list", "show MCP servers"),
    ("/tools", "list tools"),
    ("/key", "change API key"),
    ("/clear", "clear screen"),
    ("/exit", "quit"),
]


def _score(query: str, command: str) -> int | None:
    """Rank a command against what the user typed.

    Prefix matches win, then "spelling" matches (letters appear in order),
    then plain substring matches. Returns None when it should be hidden.
    """
    q = query.lower()
    cmd = command.lower()
    if not q.startswith("/"):
        return None
    if q == "/":
        return 0
    if cmd.startswith(q):
        return 100
    body = q[1:]
    name = cmd[1:]
    # subsequence match: "/mdl" -> "/model"
    pos = 0
    for ch in name:
        if pos < len(body) and ch == body[pos]:
            pos += 1
    if body and pos == len(body):
        return 50
    if body in name:
        return 25
    return None


def match_commands(query: str) -> list[tuple[str, str]]:
    """Commands matching `query`, best first (used by the popup)."""
    ranked: list[tuple[int, int, str, str]] = []
    for order, (cmd, desc) in enumerate(COMMANDS):
        score = _score(query, cmd)
        if score is not None:
            ranked.append((-score, order, cmd, desc))
    ranked.sort()
    return [(cmd, desc) for _, _, cmd, desc in ranked]


class CommandPopup(Static):
    """The `/` command suggestion list.

    A Static with `can_focus = False`-style remount each time it is drawn, so
    the selected row is visibly highlighted by markup rather than CSS state.
    """

    def show(self) -> None:
        self.styles.display = "block"

    def hide(self) -> None:
        self.styles.display = "none"


class ChatInput(TextArea):
    """Multiline input where Enter sends (Shift+Enter = newline).

    When the slash-command popup is open: ↑/↓ move (or Ctrl+N/Ctrl+P, which
    Termux keyboards always have), Tab completes, Enter completes + runs,
    Esc dismisses. When closed, these keys fall back to TextArea's normal
    behavior.
    """

    BINDINGS = [
        Binding("enter", "submit", "Send", priority=True),
        Binding("down", "complete_down", "", priority=True),
        Binding("up", "complete_up", "", priority=True),
        Binding("ctrl+n", "complete_down", "", priority=True),
        Binding("ctrl+p", "complete_up", "", priority=True),
        Binding("tab", "complete_tab", "", priority=True),
        Binding("escape", "complete_escape", "", priority=True),
    ]

    def action_submit(self) -> None:
        if self.app.complete_open:
            self.app.complete_accept(run=True)
        else:
            self.app.submit_input()

    def action_complete_down(self) -> None:
        if self.app.complete_open:
            self.app.complete_move(1)
        else:
            self.action_cursor_down()

    def action_complete_up(self) -> None:
        if self.app.complete_open:
            self.app.complete_move(-1)
        else:
            self.action_cursor_up()

    def action_complete_tab(self) -> None:
        if self.app.complete_open:
            self.app.complete_accept()
        else:
            self.insert("\t" if self.indent_type == "tabs" else "    ")

    def action_complete_escape(self) -> None:
        if self.app.complete_open:
            self.app.complete_close()
        else:
            self.screen.focus_next()


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

# ---------- violet theme ----------
#
# One hue family (pink → violet → indigo), used as smooth gradients instead of
# flat colours. Anything that used to be GitHub-green is now violet.
GRADIENT = [
    "#ff79c6",  # pink
    "#f472d0",
    "#e36bf5",
    "#c77dff",  # violet
    "#a855f7",
    "#8b5cf6",
    "#7c5cff",
    "#6366f1",  # indigo
]
LOGO = "CliAI"
TAGLINE = "minimalist ai · in your terminal"


def _hex2rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb2hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, c)) for c in rgb))


def mix(a: str, b: str, t: float) -> str:
    """Blend two hex colours, t=0 → a, t=1 → b."""
    ra, rb = _hex2rgb(a), _hex2rgb(b)
    return _rgb2hex(tuple(round(x + (y - x) * t) for x, y in zip(ra, rb)))


def gradient_color(t: float) -> str:
    """Colour at position t (0..1) along the theme gradient."""
    t = max(0.0, min(1.0, t))
    pos = t * (len(GRADIENT) - 1)
    i = int(pos)
    if i >= len(GRADIENT) - 1:
        return GRADIENT[-1]
    return mix(GRADIENT[i], GRADIENT[i + 1], pos - i)


def gradient_text(text: str, offset: float = 0.0, span: float = 1.0) -> str:
    """Markup rendering `text` as a left→right gradient (offset animates it)."""
    chars = []
    n = max(1, len(text) - 1)
    for i, ch in enumerate(text):
        t = offset + (i / n) * span
        # wrap the gradient around so it can slide forever
        t = t % 1.0
        chars.append(f"[{gradient_color(t)}]{ch}[/]")
    return "".join(chars)


def gradient_bar(width: int, offset: float = 0.0) -> str:
    """A solid gradient rule, e.g. under the header."""
    return "".join(
        f"[{gradient_color((offset + i / max(1, width - 1)) % 1.0)}]━[/]"
        for i in range(width)
    )


PURPLE = "#a855f7"
PURPLE_SOFT = "#c77dff"
PURPLE_DIM = "#6d40b8"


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


class SplashBlock(Vertical):
    """The startup animation: a block-built logo with a flowing gradient."""

    def __init__(self) -> None:
        super().__init__()
        self._art = Static("", classes="splash-art")
        self._tag = Static(TAGLINE, classes="splash-tag")
        self._stage = Static("", classes="splash-msg")
        self.add_class("splash")

    def compose(self) -> ComposeResult:
        yield self._art
        yield self._tag
        yield self._stage

    def set_art(self, text: str, offset: float = 0.0) -> None:
        self._art.update(f"[bold]{gradient_text(text, offset, 0.6)}[/]")

    def set_stage(self, stage: str) -> None:
        self._stage.update(f"[{PURPLE_SOFT}]✓ {stage}[/]")


class UserBlock(Static):
    def __init__(self, text: str):
        super().__init__(f"[bold {PURPLE_SOFT}]›[/] {text}")
        self.add_class("user")


class ReasoningBlock(Vertical):
    """The model's chain of thought, streamed live in dim text."""

    def __init__(self):
        super().__init__()
        self._text = ""
        self._body = Static("")
        self.add_class("reasoning")

    def compose(self) -> ComposeResult:
        yield Static(f"[{PURPLE_SOFT}]thinking[/]", classes="reasoning-label")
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
            return (
                f"[{PURPLE_SOFT}]{SPINNER[self._frame]}[/] "
                f"[{PURPLE_SOFT}]{self._tool_name}[/][dim]…[/]"
            )
        head = f"[{PURPLE_SOFT}]→[/] [bold {PURPLE_SOFT}]{self._tool_name}[/]"
        return head + (f"\n[dim]{self._detail}[/]" if self._detail else "")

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
        self.update(f"{self._render_text()}\n[#b9a8d8]{shown}[/]")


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


class MenuScreen(ModalScreen[str | None]):
    """Simple arrow-key menu. Dismisses with the chosen option (or None)."""

    CSS = """
    MenuScreen { align: center middle; background: rgba(8,4,16,0.75); }
    #menu-box { width: 60; height: auto; border: thick #a855f7; background: #130d24; padding: 1 2; }
    #menu-title { color: #c77dff; text-style: bold; margin-bottom: 1; }
    #menu-hint { color: #9a86c4; margin-top: 1; }
    """

    def __init__(self, title: str, options: list[str]):
        super().__init__()
        self._title = title
        self._options = options
        self._cursor = 0

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(self._title, id="menu-title"),
            Static("", id="menu-list"),
            Static("↑↓ move · Enter select · Esc cancel", id="menu-hint"),
            id="menu-box",
        )

    def on_mount(self) -> None:
        self.focus()
        self._draw()

    def _draw(self) -> None:
        lines = [
            f"{'→' if i == self._cursor else ' '} {opt}"
            for i, opt in enumerate(self._options)
        ]
        self.query_one("#menu-list", Static).update("\n".join(lines))

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "enter":
            self.dismiss(self._options[self._cursor])
        elif event.key == "up":
            self._cursor = max(0, self._cursor - 1)
            self._draw()
        elif event.key == "down":
            self._cursor = min(len(self._options) - 1, self._cursor + 1)
            self._draw()
        else:
            return
        event.prevent_default()
        event.stop()


class ModelPicker(ModalScreen[str | None]):
    """OpenCode-style model picker: type to filter, arrows to move, Enter to pick."""

    CSS = """
    ModelPicker { align: center middle; background: rgba(8,4,16,0.75); }
    #picker-box { width: 70; height: auto; border: thick #a855f7; background: #130d24; padding: 1 2; }
    #picker-title { color: #c77dff; text-style: bold; margin-bottom: 1; }
    #picker-hint { color: #9a86c4; margin-top: 1; }
    """

    def __init__(self, models: list[str], current: str):
        super().__init__()
        self._models = models
        self._current = current
        self._filter = ""
        self._cursor = 0

    @property
    def _filtered(self) -> list[str]:
        f = self._filter.lower()
        return [m for m in self._models if f in m.lower()] if f else list(self._models)

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Select model", id="picker-title"),
            Static("", id="picker-list"),
            Static("type to filter · ↑↓ move · Enter select · Esc cancel", id="picker-hint"),
            id="picker-box",
        )

    def on_mount(self) -> None:
        self.focus()
        filtered = self._filtered
        if self._current in filtered:
            self._cursor = filtered.index(self._current)
        self._draw()

    def _draw(self) -> None:
        filtered = self._filtered
        lines = []
        for i, m in enumerate(filtered):
            mark = "→" if i == self._cursor else " "
            cur = " (current)" if m == self._current else ""
            lines.append(f"{mark} {m}{cur}")
        self.query_one("#picker-list", Static).update("\n".join(lines) or "(no matches)")

    def on_key(self, event) -> None:
        key = event.key
        if key == "escape":
            self.dismiss(None)
        elif key == "enter":
            filtered = self._filtered
            self.dismiss(filtered[self._cursor] if filtered else None)
        elif key == "up":
            self._cursor = max(0, self._cursor - 1)
            self._draw()
        elif key == "down":
            self._cursor = min(len(self._filtered) - 1, self._cursor + 1)
            self._draw()
        elif key == "backspace":
            self._filter = self._filter[:-1]
            self._cursor = 0
            self._draw()
        elif len(key) == 1 and key.isprintable():
            self._filter += key
            self._cursor = 0
            self._draw()
        else:
            return
        event.prevent_default()
        event.stop()


class McpAddScreen(ModalScreen[dict | None]):
    """Step-by-step wizard: name → URL → transport → auth → header → token.

    Dismisses with {"name": ..., "config": {...}} or None on cancel.
    """

    CSS = """
    McpAddScreen { align: center middle; background: rgba(8,4,16,0.75); }
    #mcp-box { width: 70; height: auto; border: thick #a855f7; background: #130d24; padding: 1 2; }
    #mcp-title { color: #c77dff; text-style: bold; margin-bottom: 1; }
    #mcp-hint { color: #9a86c4; margin-top: 1; }
    #mcp-input { margin-top: 1; }
    """

    STEPS = ["name", "url", "transport", "auth", "header", "token"]

    def __init__(self):
        super().__init__()
        self._step = 0
        self._data: dict = {}
        self._cursor = 0

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static("Add MCP server", id="mcp-title"),
            Static("", id="mcp-body"),
            Input(id="mcp-input"),
            Static("", id="mcp-hint"),
            id="mcp-box",
        )

    def on_mount(self) -> None:
        self._show_step()

    @property
    def _step_name(self) -> str:
        return self.STEPS[self._step]

    def _show_step(self) -> None:
        step = self._step_name
        body = self.query_one("#mcp-body", Static)
        hint = self.query_one("#mcp-hint", Static)
        inp = self.query_one("#mcp-input", Input)
        self._cursor = 0
        if step == "name":
            body.update("Server name:")
            hint.update("Enter name · Esc cancel")
            inp.styles.display = "block"
            inp.placeholder = "e.g. myserver (blank = use hostname)"
            inp.value = ""
            inp.focus()
        elif step == "url":
            body.update("MCP server URL (link):")
            hint.update("Enter URL · Esc cancel")
            inp.styles.display = "block"
            inp.placeholder = "http://localhost:8000/mcp"
            inp.value = ""
            inp.focus()
        elif step == "transport":
            body.update("Transport:\n→ streamable HTTP\n  SSE")
            hint.update("↑↓ move · Enter select · Esc cancel")
            inp.styles.display = "none"
            self.focus()
        elif step == "auth":
            body.update("Does it need sign-in (auth header)?\n→ No auth\n  Yes — header + token")
            hint.update("↑↓ move · Enter select · Esc cancel")
            inp.styles.display = "none"
            self.focus()
        elif step == "header":
            body.update("Header name:")
            hint.update("Enter header name · Esc cancel")
            inp.styles.display = "block"
            inp.placeholder = "Authorization"
            inp.value = "Authorization"
            inp.focus()
        elif step == "token":
            body.update("Bearer token:")
            hint.update("Enter token (stored as 'Bearer <token>') · Esc cancel")
            inp.styles.display = "block"
            inp.placeholder = "your token"
            inp.value = ""
            inp.focus()

    def _next(self) -> None:
        self._step += 1
        if self._step >= len(self.STEPS):
            self._finish()
        else:
            self._show_step()

    def _finish(self) -> None:
        from urllib.parse import urlparse

        name = self._data.get("name") or urlparse(self._data["url"]).hostname or "mcp"
        cfg: dict = {"url": self._data["url"]}
        if self._data.get("transport") == "SSE":
            cfg["transport"] = "sse"
        if self._data.get("auth"):
            token = self._data.get("token", "")
            if token.lower().startswith("bearer "):
                token = token[7:]
            cfg["headers"] = {self._data.get("header") or "Authorization": f"Bearer {token}"}
        self.dismiss({"name": name, "config": cfg})

    def on_input_submitted(self, event: Input.Submitted) -> None:
        step = self._step_name
        value = event.value.strip()
        if step == "name":
            self._data["name"] = value
        elif step == "url":
            if not value.startswith(("http://", "https://")):
                self.query_one("#mcp-hint", Static).update("URL must start with http:// or https://")
                return
            self._data["url"] = value
        elif step == "header":
            self._data["header"] = value or "Authorization"
        elif step == "token":
            self._data["token"] = value
        self._next()

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(None)
            return
        step = self._step_name
        if step in ("transport", "auth"):
            options = 2
            if event.key == "up":
                self._cursor = max(0, self._cursor - 1)
            elif event.key == "down":
                self._cursor = min(options - 1, self._cursor + 1)
            elif event.key == "enter":
                if step == "transport":
                    self._data["transport"] = "SSE" if self._cursor == 1 else "streamable HTTP"
                else:
                    self._data["auth"] = self._cursor == 1
                    if not self._data["auth"]:
                        self._step = len(self.STEPS)  # skip header/token
                        self._finish()
                        event.prevent_default()
                        event.stop()
                        return
                self._next()
            else:
                return
            # redraw choice highlight
            if step == "transport":
                lines = ["streamable HTTP", "SSE"]
            else:
                lines = ["No auth", "Yes — header + token"]
            self.query_one("#mcp-body", Static).update(
                "\n".join(f"{'→' if i == self._cursor else ' '} {line}" for i, line in enumerate(lines))
            )
            event.prevent_default()
            event.stop()


class CliAIApp(App):
    TITLE = "CliAI"
    CSS = """
    Screen { layout: vertical; background: #0b0714; color: #ece7fa; }
    #header { height: 1; padding: 0 2; }
    #logo { width: auto; text-style: bold; }
    #headinfo { width: 1fr; text-align: right; color: #9a86c4; }
    #rule { height: 1; padding: 0 2; }
    .splash { height: auto; margin: 1 0 1 0; padding: 0 1; }
    .splash-art { height: auto; }
    .splash-tag { height: auto; color: #9a86c4; margin-top: 1; }
    .splash-msg { height: auto; color: #c77dff; margin-top: 1; }
    #messages { height: 1fr; padding: 1 2; }
    #complete { display: none; height: auto; max-height: 12; margin: 0 2; padding: 0 1; background: #150e2b; border: solid #3b2a63; }
    #input { height: 5; border: solid #3b2a63; margin: 0 2; padding: 0 1; background: #100a1e; }
    #input:focus { border: solid #a855f7; }
    #statusbar { height: 1; padding: 0 2; color: #9a86c4; }
    .user { color: #f3e8ff; text-style: bold; margin: 1 0 0 0; }
    .user-mark { color: #c77dff; text-style: bold; }
    .tool { color: #a48bc9; margin: 1 0 0 2; }
    .info { color: #d8cdf0; margin: 1 0 0 0; }
    .welcome { margin: 0 0 1 0; }
    .error { color: #ff7b9c; margin: 1 0 0 0; }
    .reasoning { margin: 1 0 0 2; border-left: thick #3b2a63; padding: 0 0 0 1; }
    .reasoning-label { color: #b98bff; text-style: italic; }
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
        self._complete_items: list[tuple[str, str]] = []  # (completion, description)
        self._complete_index = 0
        self._complete_rendered: list[str] = []
        self._gradient_pos = 0.0
        self._splash_step = 0

    # ---------- layout ----------

    def compose(self) -> ComposeResult:
        yield Horizontal(Static(LOGO, id="logo"), Static("", id="headinfo"), id="header")
        yield Static("", id="rule")
        yield VerticalScroll(id="messages")
        yield Static("", id="complete")
        yield ChatInput(id="input", soft_wrap=True)
        yield Static("", id="statusbar")

    async def on_mount(self) -> None:
        self.query_one("#input", ChatInput).focus()
        self.set_interval(0.06, self._tick)
        self._draw_header()
        self._refresh_chrome()
        # The intro occupies the top of the chat area first, so it has to be
        # mounted before any history or welcome content.
        splash = SplashBlock()
        await self._messages().mount(splash)
        await self._render_history()
        # The animation plays on every start and never blocks input.
        self.run_worker(self._intro(splash), exclusive=False)
        self._scroll()

    def _tick(self) -> None:
        """Advance every animation: header gradient, logo pulse, spinners."""
        self._frame = (self._frame + 1) % len(SPINNER)
        self._gradient_pos = (self._gradient_pos + 0.012) % 1.0
        for block in self._spinners:
            block.tick()
        self._draw_header()
        # gentle "breathing" of the logo brightness
        if self._busy:
            self.query_one("#statusbar", Static).update(
                f"[{PURPLE_SOFT}]{SPINNER[self._frame]}[/] "
                f"[{PURPLE}]{gradient_text('thinking…', self._gradient_pos, 0.3)}[/]"
                f"  ·  {self._status_text()}"
            )

    def _draw_header(self) -> None:
        logo = self.query_one("#logo", Static)
        logo.update(f"[bold]{gradient_text(LOGO, self._gradient_pos, 0.45)}[/]")
        width = max(10, self.size.width - 4)
        self.query_one("#rule", Static).update(gradient_bar(width, self._gradient_pos))

    async def _intro(self, splash: SplashBlock) -> None:
        """Startup animation, played inside the chat area.

        The logo builds itself out of blocks while a gradient sweeps across it,
        then it dims away and the welcome card appears. Input is live the whole
        time — the animation never blocks chatting.
        """
        try:
            # 1. the mark assembles, left to right
            marks = ["", "▌", "▐▌", "█▌", "█▐", "██"]
            for step in marks:
                splash.set_art(step, self._gradient_pos)
                await asyncio.sleep(0.045)
            # 2. the name types itself in, gradient flowing
            for n in range(len(LOGO) + 1):
                splash.set_art(marks[-1] + "  " + LOGO[:n], self._gradient_pos)
                self._gradient_pos = (self._gradient_pos + 0.06) % 1.0
                await asyncio.sleep(0.05)
            # 3. a shimmer sweeps across the finished logo
            for i in range(10):
                splash.set_art(marks[-1] + "  " + LOGO, self._gradient_pos + i * 0.04)
                await asyncio.sleep(0.035)
            splash.set_stage("ready")
            await asyncio.sleep(0.18)
            # 4. fade out, then hand the area to the welcome card
            for opacity in (0.75, 0.5, 0.25):
                splash.styles.opacity = opacity
                await asyncio.sleep(0.04)
            splash.remove()
        except Exception:  # noqa: BLE001
            # an interrupted animation must never break the session
            try:
                splash.remove()
            except Exception:  # noqa: BLE001
                pass
        if not self.session.messages or len(self.session.messages) <= 1:
            await self._welcome()
        self._scroll()

    # ---------- helpers ----------

    def _messages(self) -> VerticalScroll:
        return self.query_one("#messages", VerticalScroll)

    def _scroll(self) -> None:
        self._messages().scroll_end(animate=False)

    def _status_text(self) -> str:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "none"
        sep = f" [{PURPLE_DIM}]·[/] "
        base = (
            f"[{PURPLE_SOFT}]{self.agent.model}[/]"
            f"{sep}[dim]session {self.session.id}[/]"
            f"{sep}[dim]mcp: {mcp}[/]"
        )
        if self.size.width < 60:
            # narrow phone screen: only what fits, no clipped hints
            return f"[{PURPLE_SOFT}]{self.agent.model}[/]{sep}[dim]mcp: {mcp}[/]"
        return base + f"{sep}[dim]Enter send · Tab complete · Ctrl+C stop · Ctrl+Q quit[/]"

    def _refresh_chrome(self) -> None:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "no mcp"
        self.query_one("#headinfo", Static).update(
            f"[dim]v{__version__}[/] [{PURPLE_DIM}]·[/] [dim]{self.agent.model}[/]"
            f" [{PURPLE_DIM}]·[/] [{PURPLE_DIM}]{mcp}[/]"
        )
        self.query_one("#statusbar", Static).update(self._status_text())

    async def _info(self, text: str, cls: str = "info") -> None:
        w = Static(text)
        w.add_class(cls)
        await self._messages().mount(w)
        self._scroll()

    async def _welcome(self) -> None:
        mcp = ", ".join(self.mcp.connected) if self.mcp.connected else "none"
        if self.size.height < 20:
            # Short screen (typical on a phone with the keyboard up): keep it
            # to two lines so the chat history stays visible.
            body = (
                f"[bold]{gradient_text(LOGO, self._gradient_pos, 0.5)}[/]"
                f" [dim]v{__version__} · {self.agent.model} · mcp {mcp}[/]\n"
                "  [dim]/help for commands · !<cmd> runs a shell command[/]"
            )
            await self._messages().mount(Static(body, classes="info welcome"))
            self._scroll()
            return
        body = "\n".join(
            [
                f"[bold]{gradient_text(LOGO, self._gradient_pos, 0.5)}[/]"
                f"  [dim]{TAGLINE}[/]",
                "",
                f"  [{PURPLE_DIM}]version[/]  {__version__}",
                f"  [{PURPLE_DIM}]model  [/]  {self.agent.model}",
                f"  [{PURPLE_DIM}]mcp    [/]  {mcp} ({len(self.mcp.openai_tools())} tools)",
                f"  [{PURPLE_DIM}]session[/]  {self.session.id}",
                "",
                "  [dim]/help for commands · !<cmd> runs a shell command[/]",
            ]
        )
        w = Static(body, classes="info welcome")
        await self._messages().mount(w)
        self._scroll()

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

    # ---------- slash-command completion ----------

    @property
    def complete_open(self) -> bool:
        return bool(self._complete_items)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.control.id == "input":
            self._update_completion(event.control.text)

    def _update_completion(self, text: str) -> None:
        items: list[tuple[str, str]] = []
        if text.startswith("/") and not self._busy and "\n" not in text:
            # Only suggest while typing the command word itself, not its args.
            # "/mcp " still suggests "/mcp add" and "/mcp list".
            if " " not in text.rstrip():
                items = match_commands(text)
            elif text.startswith("/mcp "):
                items = match_commands(text)
            else:
                items = []
        self._complete_items = items
        self._complete_index = 0
        if items:
            self._draw_completion()
        else:
            self.complete_close()

    def _draw_completion(self) -> None:
        # Phone screens are short: show a window around the selection so the
        # list never gets clipped, with a hint line for Termux users.
        total = len(self._complete_items)
        # 8 rows on a normal terminal, fewer on a short phone screen so the
        # input box always stays visible.
        limit = max(3, min(8, self.size.height - 11))
        if total <= limit:
            start, end = 0, total
        else:
            start = max(0, min(self._complete_index - limit // 2, total - limit))
            end = start + limit
        lines = []
        if start:
            lines.append(f"   [dim]↑ {start} more[/]")
        for i in range(start, end):
            cmd, desc = self._complete_items[i]
            if i == self._complete_index:
                lines.append(f"[bold #0b0714 on #c77dff] › {cmd} [/] [#c77dff]{desc}[/]")
            else:
                lines.append(f"   [bold #ece7fa]{cmd}[/]  [#9a86c4]{desc}[/]")
        if end < total:
            lines.append(f"   [dim]↓ {total - end} more[/]")
        lines.append(
            f"[dim]↑↓/Ctrl+N·P move · Tab complete · Enter run · Esc close"
            f"  ({self._complete_index + 1}/{total})[/]"
        )
        popup = self.query_one("#complete", Static)
        popup.update("\n".join(lines))
        popup.styles.display = "block"
        self._complete_rendered = lines

    def complete_move(self, delta: int) -> None:
        if not self._complete_items:
            return
        self._complete_index = (self._complete_index + delta) % len(self._complete_items)
        self._draw_completion()

    def complete_accept(self, run: bool = False) -> None:
        if not self._complete_items:
            return
        cmd = self._complete_items[self._complete_index][0]
        ta = self.query_one("#input", ChatInput)
        typed = ta.text.strip()
        if run and typed in {c for c, _ in COMMANDS} and (
            cmd == typed or cmd.startswith(typed + " ")
        ):
            # They already typed a complete command, e.g. "/mcp" + Enter.
            self.complete_close()
            self.submit_input()
            return
        self.complete_close()
        ta.text = cmd + " "
        ta.move_cursor((0, len(cmd) + 1))
        ta.focus()
        if run:
            self.submit_input()

    def complete_close(self) -> None:
        self._complete_items = []
        self._complete_index = 0
        self.query_one("#complete", Static).styles.display = "none"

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
                self._worker = self._open_model_picker()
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
            sub = arg.lower()
            if sub == "add":
                self._worker = self._open_mcp_add_worker()
            elif sub == "list":
                self._worker = self._mcp_info_worker()
            else:
                self._worker = self._mcp_menu_worker()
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
    async def _open_model_picker(self) -> None:
        client = Client(self.cfg.base_url, self.cfg.api_key)
        try:
            models = await client.list_models()
        except Exception as e:  # noqa: BLE001
            await self._info(f"✗ {e}", "error")
            return
        if not models:
            await self._info("no models returned", "error")
            return
        chosen = await self.push_screen(ModelPicker(models, self.agent.model), wait_for_dismiss=True)
        if chosen:
            self.agent.model = chosen
            self.cfg.model = chosen
            self.cfg.save()
            self.session.model = chosen
            self._refresh_chrome()
            await self._info(f"model: {chosen}")

    @work
    async def _mcp_menu_worker(self) -> None:
        choice = await self.push_screen(MenuScreen("MCP", ["Add MCP server", "Show servers"]), wait_for_dismiss=True)
        if choice == "Add MCP server":
            await self._open_mcp_add()
        elif choice == "Show servers":
            await self._mcp_info_worker()

    @work
    async def _mcp_info_worker(self) -> None:
        if not self.mcp.servers:
            await self._info("no MCP servers configured — use /mcp add or edit ~/.cliai/mcp.json")
        else:
            lines = [f"● {s}" for s in self.mcp.connected]
            lines += [f"✗ {s}: {e}" for s, e in self.mcp.errors.items()]
            lines.append(f"{len(self.mcp.openai_tools())} tool(s) available")
            await self._info("\n".join(lines))

    @work
    async def _open_mcp_add_worker(self) -> None:
        await self._open_mcp_add()

    async def _open_mcp_add(self) -> None:
        from .config import add_mcp_server

        data = await self.push_screen(McpAddScreen(), wait_for_dismiss=True)
        if not data:
            return
        name, cfg = data["name"], data["config"]
        add_mcp_server(name, cfg)
        ok = await self.mcp.add_server(name, cfg)
        self.agent.refresh_mcp_tools(self.mcp)
        self._refresh_chrome()
        if ok:
            await self._info(f"✓ MCP server '{name}' connected — {len(self.mcp.openai_tools())} tool(s) total")
        else:
            await self._info(
                f"✗ could not connect '{name}': {self.mcp.errors.get(name, 'unknown error')} (saved to ~/.cliai/mcp.json anyway)",
                "error",
            )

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
