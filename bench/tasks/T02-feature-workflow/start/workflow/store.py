"""Persistenz als JSON-Datei."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .errors import StoreError


class JsonStore:
    """Liest und schreibt den Aufgabenbestand.

    Die Datei enthält ein Objekt mit dem Schlüssel ``tasks``. Beim Speichern
    wird atomar über eine temporäre Datei im gleichen Verzeichnis geschrieben.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"tasks": []}
        try:
            with self.path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except json.JSONDecodeError as exc:
            raise StoreError(f"ungültiges JSON in {self.path}: {exc}") from exc
        except OSError as exc:
            raise StoreError(f"Speicher {self.path} nicht lesbar: {exc}") from exc
        if not isinstance(data, dict):
            raise StoreError("Speicher muss ein JSON-Objekt sein")
        tasks = data.get("tasks", [])
        if not isinstance(tasks, list):
            raise StoreError("Feld 'tasks' muss eine Liste sein")
        for task in tasks:
            if not isinstance(task, dict) or "id" not in task or "title" not in task:
                raise StoreError("Aufgabe ohne id oder title im Speicher")
        data["tasks"] = tasks
        return data

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
