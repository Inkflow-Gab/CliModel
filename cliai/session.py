"""Chat sessions, persisted to ~/.cliai/sessions/<id>.json."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import sessions_dir


@dataclass
class Session:
    id: str
    model: str
    messages: list = field(default_factory=list)
    created: str = ""

    @classmethod
    def new(cls, model: str) -> "Session":
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return cls(
            id=f"{stamp}-{uuid.uuid4().hex[:4]}",
            model=model,
            created=datetime.now().isoformat(timespec="seconds"),
        )

    def path(self) -> Path:
        return sessions_dir() / f"{self.id}.json"

    def save(self) -> None:
        sessions_dir().mkdir(parents=True, exist_ok=True)
        self.path().write_text(
            json.dumps(
                {"id": self.id, "model": self.model, "created": self.created, "messages": self.messages},
                indent=2,
            )
        )

    @classmethod
    def load(cls, session_id: str) -> "Session | None":
        p = sessions_dir() / f"{session_id}.json"
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            return None
        return cls(
            id=data.get("id", session_id),
            model=data.get("model", ""),
            messages=data.get("messages", []),
            created=data.get("created", ""),
        )

    @classmethod
    def latest(cls) -> "Session | None":
        d = sessions_dir()
        if not d.exists():
            return None
        files = sorted(d.glob("*.json"))
        return cls.load(files[-1].stem) if files else None

    @classmethod
    def list_all(cls) -> list["Session"]:
        d = sessions_dir()
        if not d.exists():
            return []
        out = []
        for f in sorted(d.glob("*.json"), reverse=True):
            s = cls.load(f.stem)
            if s:
                out.append(s)
        return out
