"""Config loading/saving. Stored in ~/.cliai/config.json (override with $CLIAI_HOME)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://bansos.gratis/v1"


def config_dir() -> Path:
    return Path(os.environ.get("CLIAI_HOME", Path.home() / ".cliai"))


def config_path() -> Path:
    return config_dir() / "config.json"


def sessions_dir() -> Path:
    return config_dir() / "sessions"


@dataclass
class Config:
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = ""
    mcp_servers: dict = field(default_factory=dict)

    def save(self) -> None:
        d = config_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = config_path()
        p.write_text(json.dumps(asdict(self), indent=2))
        try:
            os.chmod(p, 0o600)  # contains the API key
        except OSError:
            pass

    @classmethod
    def load(cls) -> "Config | None":
        p = config_path()
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            return None
        cfg = cls(
            base_url=data.get("base_url", DEFAULT_BASE_URL),
            api_key=data.get("api_key", ""),
            model=data.get("model", ""),
            mcp_servers=data.get("mcp_servers", {}) or {},
        )
        cfg.apply_env()
        return cfg

    def apply_env(self) -> None:
        """Environment variables override the file (handy for scripts/CI)."""
        self.api_key = (
            os.environ.get("CLIAI_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or self.api_key
        )
        self.base_url = os.environ.get("CLIAI_BASE_URL") or self.base_url
        self.model = os.environ.get("CLIAI_MODEL") or self.model


def add_mcp_server(name: str, server_cfg: dict) -> None:
    """Save (or overwrite) one MCP server in ~/.cliai/mcp.json."""
    path = config_dir() / "mcp.json"
    data: dict = {"mcpServers": {}}
    if path.exists():
        try:
            data = json.loads(path.read_text()) or data
        except (json.JSONDecodeError, OSError):
            pass
    data.setdefault("mcpServers", {})[name] = server_cfg
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def load_mcp_servers(extra_paths: list[str] | None = None) -> dict:
    """Merge MCP server definitions from every known location.

    Priority (later wins): ~/.cliai/mcp.json < ./mcp.json < --mcp files < config.json
    """
    servers: dict = {}
    candidates = [config_dir() / "mcp.json", Path("mcp.json")]
    for extra in extra_paths or []:
        candidates.append(Path(extra).expanduser())
    for path in candidates:
        if path.exists():
            try:
                data = json.loads(path.read_text())
                servers.update(data.get("mcpServers", data) or {})
            except (json.JSONDecodeError, OSError):
                pass
    cfg = Config.load()
    if cfg:
        servers.update(cfg.mcp_servers)
    return servers
