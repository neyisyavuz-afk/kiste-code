"""Datenmodell einer Aufgabe."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


STATES = ("todo", "doing", "done")


def utc_now() -> str:
    """Aktueller UTC-Zeitstempel in ISO-8601-Form (Sekunden)."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Task:
    """Eine Aufgabe im Board."""

    id: str
    title: str
    state: str = "todo"
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "state": self.state,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        return cls(
            id=str(data["id"]),
            title=str(data["title"]),
            state=str(data.get("state", "todo")),
            created_at=str(data.get("created_at", utc_now())),
            updated_at=str(data.get("updated_at", utc_now())),
        )
