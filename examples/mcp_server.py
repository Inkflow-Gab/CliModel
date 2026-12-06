"""A tiny example MCP server (stdio). Run: python3 examples/mcp_server.py

Uses the `mcp` package's FastMCP. CliAI connects to it automatically when
it's listed in mcp.json, and the model can call its tools.
"""

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

mcp = FastMCP("demo")


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@mcp.tool()
def shout(text: str) -> str:
    """Return the text in uppercase."""
    return text.upper()


if __name__ == "__main__":
    mcp.run()
