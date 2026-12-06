"""CliAI entry point.

Usage:
  CliAI                  open the chat (first run: setup wizard)
  CliAI --continue       resume your last session
  CliAI --session <id>   resume a specific session
  CliAI --model <name>   use a specific model
  CliAI -p "prompt"      one-shot answer, no chat
  CliAI --list-models    verify the key and list models
  CliAI --mcp <file>     extra MCP config file
  CliAI --no-mcp         don't connect MCP servers
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__
from .agent import Agent
from .client import Client
from .config import Config, load_mcp_servers
from .mcp_client import MCPManager
from .session import Session
from .ui import chat_loop, console, run_turn, setup_wizard


def _version_text() -> str:
    return f"CliAI {__version__}"


def _doctor() -> int:
    """Explain which copy of CliAI is running, and warn if it is stale.

    This exists because "I updated but nothing changed" is almost always one of:
    an old install shadowing the checkout, or a checkout that was never pulled.
    """
    import importlib.util
    import shutil
    from pathlib import Path

    pkg = Path(__file__).resolve().parent
    entry = shutil.which("CliAI") or "(not on PATH)"
    print(f"CliAI        {__version__}")
    print(f"python       {sys.version.split()[0]}  ({sys.executable})")
    print(f"code         {pkg}")
    print(f"command      {entry}")

    root = pkg.parent
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        for line in pyproject.read_text().splitlines():
            if line.startswith("version ="):
                repo_ver = line.split("=")[1].strip().strip('"')
                if repo_ver != __version__:
                    print(f"checkout     {repo_ver} (reinstall to pick it up)")
                else:
                    print(f"checkout     {repo_ver}")
                break
        print("reinstall    pip install --upgrade .")

    # A leftover non-editable copy in site-packages is the classic cause of
    # "I updated but it behaves exactly the same".
    import site

    stale = []
    for d in [*site.getsitepackages(), site.getusersitepackages()]:
        cand = Path(d) / "cliai" / "__init__.py"
        if cand.exists() and cand.resolve().parent != pkg:
            stale.append(str(cand))
    if stale:
        print("warning      an older copy is also installed:")
        for c in stale:
            print(f"             {c}")
        print("             remove it: pip uninstall -y cliai && pip install --upgrade .")
    print(f"config       {Path.home() / '.cliai' / 'config.json'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="CliAI", description="Minimalist AI CLI with Python execution and MCP support.")
    p.add_argument("--continue", dest="continue_", action="store_true", help="resume the last session")
    p.add_argument("--session", metavar="ID", help="resume a specific session by id")
    p.add_argument("--model", metavar="NAME", help="model to use")
    p.add_argument("--base-url", metavar="URL", help="API base URL (default https://bansos.gratis/v1)")
    p.add_argument("--api-key", metavar="KEY", help="API key (skips the prompt)")
    p.add_argument("--mcp", metavar="FILE", action="append", default=[], help="extra MCP config file (repeatable)")
    p.add_argument("--no-mcp", action="store_true", help="don't connect MCP servers")
    p.add_argument("--plain", action="store_true", help="use the simple line-based UI instead of the full-screen TUI")
    p.add_argument("-p", "--prompt", metavar="TEXT", help="one-shot prompt, then exit")
    p.add_argument("--list-models", action="store_true", help="verify the API key and list models")
    p.add_argument("--version", action="version", version=_version_text())
    p.add_argument("--doctor", action="store_true", help="show which copy of CliAI is installed and whether it is stale")
    return p


async def run(args: argparse.Namespace) -> int:
    cfg = Config.load()
    if cfg is None or not cfg.api_key:
        cfg = await setup_wizard()
    if args.base_url:
        cfg.base_url = args.base_url
    if args.api_key:
        cfg.api_key = args.api_key
    if args.model:
        cfg.model = args.model

    client = Client(cfg.base_url, cfg.api_key)

    if args.list_models:
        try:
            models = await client.list_models()
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]✗ {e}[/red]")
            return 1
        console.print(f"[green]✓ key verified[/green] — {len(models)} model(s):")
        for m in models:
            mark = " [green]← current[/green]" if m == cfg.model else ""
            console.print(f"  {m}{mark}")
        return 0

    if not cfg.model:
        console.print("[red]✗ no model selected — run CliAI once to pick one, or pass --model[/red]")
        return 1

    # --- MCP ---
    mcp = MCPManager({} if args.no_mcp else load_mcp_servers(args.mcp))
    await mcp.connect()

    agent = Agent(client, cfg.model, mcp)

    # --- session ---
    session: Session | None = None
    if args.session:
        session = Session.load(args.session)
        if session is None:
            console.print(f"[red]✗ session not found: {args.session}[/red]")
            await mcp.close()
            return 1
    elif args.continue_:
        session = Session.latest()
    if session is not None:
        agent.messages = session.messages
        agent.model = session.model or cfg.model
    else:
        session = Session.new(cfg.model)
        session.messages = agent.messages

    try:
        if args.prompt is not None:
            answer = await run_turn(agent, args.prompt, quiet=True)
            print(answer)
            session.messages = agent.messages
            session.save()
        elif args.plain or not sys.stdin.isatty() or not sys.stdout.isatty():
            await chat_loop(cfg, agent, session, mcp)
            session.messages = agent.messages
            session.save()
        else:
            from .tui import run_tui

            await run_tui(cfg, agent, session, mcp)
            session.messages = agent.messages
            session.save()
    finally:
        await mcp.close()
    return 0


def main() -> None:
    args = build_parser().parse_args()
    if args.doctor:
        sys.exit(_doctor())
    try:
        code = asyncio.run(run(args))
    except KeyboardInterrupt:
        sys.exit(130)
    sys.exit(code)


if __name__ == "__main__":
    main()
