"""Minimalist terminal UI: setup wizard + chat loop."""

from __future__ import annotations

import getpass
import sys

from rich.console import Console
from rich.text import Text

from .agent import Agent
from .client import Client
from .config import Config, DEFAULT_BASE_URL
from .mcp_client import MCPManager
from .session import Session

console = Console()

HELP = """\
commands
  /help        show this
  /model       pick a model
  /new         start a new session
  /continue    resume the last session
  /sessions    list saved sessions
  /mcp         show MCP servers and tools   /mcp add  add one (URL + auth)
  /tools       list tools the model can call
  /clear       clear the screen
  /key         change the API key
  /exit        quit

tips
  !<command>   run a shell command directly
  Ctrl+C       stop the current reply
"""


# ---------- setup wizard ----------

async def setup_wizard() -> Config:
    console.print("\n[bold]CliAI setup[/bold]  [dim](one time — saved to ~/.cliai)[/dim]\n")
    try:
        base_url = input(f"endpoint [{DEFAULT_BASE_URL}]: ").strip() or DEFAULT_BASE_URL
    except (EOFError, KeyboardInterrupt):
        console.print()
        raise SystemExit(130)

    while True:
        try:
            api_key = getpass.getpass("API key: ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            raise SystemExit(130)
        if not api_key:
            console.print("[dim]empty key — try again, or Ctrl+C to quit[/dim]")
            continue
        client = Client(base_url, api_key)
        console.print("[dim]verifying key…[/dim]", end="\r")
        try:
            models = await client.list_models()
        except Exception as e:  # noqa: BLE001
            console.print(f"\r[red]✗ {e}[/red]  [dim](check the key and endpoint)[/dim]")
            continue
        if not models:
            console.print("\r[red]✗ key works but no models were returned[/red]")
            continue
        console.print(f"\r[green]✓ key verified[/green]  [dim]{len(models)} model(s) available[/dim]")
        break

    console.print()
    for i, m in enumerate(models, 1):
        console.print(f"  [dim]{i:>2}[/dim]  {m}")
    while True:
        choice = input("\npick a model (number or name): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            model = models[int(choice) - 1]
            break
        if choice in models:
            model = choice
            break
        console.print("[dim]not a valid choice — try again[/dim]")

    cfg = Config(base_url=base_url, api_key=api_key, model=model)
    cfg.save()
    console.print(f"\n[green]✓ saved[/green]  [dim]model: {model}[/dim]\n")
    return cfg


async def pick_model(cfg: Config) -> None:
    client = Client(cfg.base_url, cfg.api_key)
    try:
        models = await client.list_models()
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]✗ {e}[/red]")
        return
    if not models:
        console.print("[dim]no models returned[/dim]")
        return
    for i, m in enumerate(models, 1):
        mark = " [green]← current[/green]" if m == cfg.model else ""
        console.print(f"  [dim]{i:>2}[/dim]  {m}{mark}")
    choice = input("pick a model (number, name, or Enter to keep): ").strip()
    if not choice:
        return
    if choice.isdigit() and 1 <= int(choice) <= len(models):
        cfg.model = models[int(choice) - 1]
    elif choice in models:
        cfg.model = choice
    else:
        console.print("[dim]not a valid choice[/dim]")
        return
    cfg.save()
    console.print(f"[green]✓ model: {cfg.model}[/green]")


async def change_key(cfg: Config) -> None:
    api_key = getpass.getpass("new API key: ").strip()
    if not api_key:
        return
    client = Client(cfg.base_url, api_key)
    try:
        await client.list_models()
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]✗ {e}[/red]")
        return
    cfg.api_key = api_key
    cfg.save()
    console.print("[green]✓ key updated[/green]")


# ---------- chat loop ----------

def _print_tool_start(name: str, arguments: str) -> None:
    preview = (arguments or "").replace("\n", " ")[:80]
    console.print(f"\n[dim]→ {name}[/dim]" + (f"  [dim]{preview}[/dim]" if preview else ""))


def _print_tool_result(result: str) -> None:
    lines = result.splitlines()
    shown = "\n".join(lines[:12])
    if len(lines) > 12:
        shown += f"\n… ({len(lines) - 12} more lines)"
    console.print(Text(shown, style="dim"))


async def run_turn(agent: Agent, text: str, quiet: bool = False) -> str:
    """Run one user turn, streaming the reply. Returns the final text."""
    final = ""
    reasoning_started = False
    try:
        async for ev in agent.run(text):
            if ev.kind == "reasoning":
                if not quiet:
                    if not reasoning_started:
                        console.print("\n[dim]thinking…[/dim]")
                        reasoning_started = True
                    console.print(ev.text, end="", style="dim", highlight=False)
            elif ev.kind == "text":
                final += ev.text
                if not quiet:
                    if reasoning_started:
                        console.print()
                        reasoning_started = False
                    console.print(ev.text, end="", highlight=False)
            elif ev.kind == "tool_start":
                if not quiet:
                    _print_tool_start(ev.name, ev.arguments)
            elif ev.kind == "tool_result":
                if not quiet:
                    _print_tool_result(ev.text)
            elif ev.kind == "error":
                console.print(f"\n[red]✗ {ev.text}[/red]")
    except KeyboardInterrupt:
        console.print("\n[dim](interrupted)[/dim]")
    if not quiet and final:
        console.print()
    return final


async def chat_loop(
    cfg: Config, agent: Agent, session: Session, mcp: MCPManager
) -> None:
    mcp_info = ", ".join(mcp.connected) if mcp.connected else "none"
    console.print(
        f"[bold]CliAI[/bold]  [dim]· {agent.model} · mcp: {mcp_info} · session {session.id}[/dim]\n"
        "[dim]type /help for commands · !<cmd> runs a shell command[/dim]\n"
    )
    for name, err in mcp.errors.items():
        console.print(f"[yellow]⚠ mcp '{name}': {err}[/yellow]")

    prompt = None
    use_ptk = False
    if sys.stdin.isatty():
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.history import FileHistory

            prompt = PromptSession(history=FileHistory(str(_history_path())))
            use_ptk = True
        except Exception:  # noqa: BLE001
            prompt = None
            use_ptk = False

    while True:
        try:
            if use_ptk:
                text = await prompt.prompt_async("› ")
            else:
                text = input("› ")
        except (EOFError, KeyboardInterrupt):
            console.print()
            break
        text = text.strip()
        if not text:
            continue
        if text in ("/exit", "/quit"):
            break
        if text.startswith("!"):
            from . import tools

            console.print(Text(tools.run_bash(text[1:].strip()), style="dim"))
            continue
        if text.startswith("/"):
            if await _slash(text, cfg, agent, session, mcp):
                break
            continue
        await run_turn(agent, text)
        session.messages = agent.messages
        session.save()


def _history_path():
    from .config import config_dir

    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "history.txt"


async def _mcp_add_plain(agent: Agent, mcp: MCPManager) -> None:
    """Line-based MCP add wizard (plain mode)."""
    from urllib.parse import urlparse

    from .config import add_mcp_server

    console.print("[bold]Add MCP server[/bold]")
    name = input("name (blank = hostname): ").strip()
    url = input("URL: ").strip()
    if not url.startswith(("http://", "https://")):
        console.print("[red]✗ URL must start with http:// or https://[/red]")
        return
    name = name or urlparse(url).hostname or "mcp"
    transport = input("transport [streamable HTTP / sse]: ").strip().lower()
    server_cfg: dict = {"url": url}
    if transport == "sse":
        server_cfg["transport"] = "sse"
    if input("needs auth? [y/N]: ").strip().lower() == "y":
        header = input("header name [Authorization]: ").strip() or "Authorization"
        token = getpass.getpass("Bearer token: ").strip()
        if token.lower().startswith("bearer "):
            token = token[7:]
        server_cfg["headers"] = {header: f"Bearer {token}"}
    add_mcp_server(name, server_cfg)
    ok = await mcp.add_server(name, server_cfg)
    agent.refresh_mcp_tools(mcp)
    if ok:
        console.print(f"[green]✓ '{name}' connected — {len(mcp.openai_tools())} tool(s) total[/green]")
    else:
        console.print(f"[red]✗ could not connect '{name}': {mcp.errors.get(name)} (saved anyway)[/red]")


async def _slash(cmd: str, cfg: Config, agent: Agent, session: Session, mcp: MCPManager) -> bool:
    """Handle a slash command. Returns True to quit."""
    parts = cmd.split(maxsplit=1)
    name = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else ""

    if name == "/help":
        console.print(HELP)
    elif name == "/model":
        await pick_model(cfg)
        agent.model = cfg.model
        session.model = cfg.model
    elif name == "/new":
        session.messages = []
        agent.messages = agent.messages[:1]  # keep system prompt
        session = Session.new(cfg.model)
        session.messages = agent.messages
        session.save()
        console.print(f"[dim]new session {session.id}[/dim]")
    elif name == "/continue":
        last = Session.latest()
        if last:
            agent.messages = last.messages
            session.messages = last.messages
            console.print(f"[dim]resumed {last.id} ({len(last.messages)} messages)[/dim]")
        else:
            console.print("[dim]no saved sessions[/dim]")
    elif name == "/sessions":
        all_s = Session.list_all()
        if not all_s:
            console.print("[dim]no saved sessions[/dim]")
        for s in all_s[:10]:
            console.print(f"  [dim]{s.created}[/dim]  {s.id}  [dim]{s.model}[/dim]")
    elif name == "/mcp":
        if arg.lower() == "add":
            await _mcp_add_plain(agent, mcp)
        elif not mcp.servers:
            console.print("[dim]no MCP servers configured — /mcp add or edit ~/.cliai/mcp.json[/dim]")
        else:
            for s in mcp.connected:
                console.print(f"  [green]●[/green] {s}")
            for s, err in mcp.errors.items():
                console.print(f"  [red]✗[/red] {s}: {err}")
            console.print(f"[dim]{len(mcp.openai_tools())} tool(s) available[/dim]")
    elif name == "/tools":
        for t in agent.tool_names():
            console.print(f"  {t}")
    elif name == "/clear":
        console.clear()
    elif name == "/key":
        await change_key(cfg)
        agent.client = Client(cfg.base_url, cfg.api_key)
    elif name in ("/exit", "/quit"):
        return True
    else:
        console.print(f"[dim]unknown command: {name} — /help for list[/dim]")
    return False
