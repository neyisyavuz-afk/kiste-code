"""Anwendungslogik für Aufgaben."""

from __future__ import annotations

import re
from typing import Any

from .errors import NotFoundError, ValidationError
from .models import STATES, Task, utc_now
from .store import JsonStore


class TaskService:
    """Fachlogik über einem :class:`JsonStore`."""

    def __init__(self, store: JsonStore) -> None:
        self.store = store
        self._data = store.load()

    def _records(self) -> list[dict[str, Any]]:
        return self._data.setdefault("tasks", [])

    def _save(self) -> None:
        self.store.save(self._data)

    def _next_id(self) -> str:
        highest = 0
        for record in self._records():
            match = re.fullmatch(r"T-(\d+)", str(record.get("id", "")))
            if match:
                highest = max(highest, int(match.group(1)))
        return f"T-{highest + 1:04d}"

    def _find(self, task_id: str) -> dict[str, Any]:
        for record in self._records():
            if record.get("id") == task_id:
                return record
        raise NotFoundError(f"Aufgabe {task_id!r} nicht gefunden")

    def add_task(self, title: str) -> Task:
        if not isinstance(title, str) or not title.strip():
            raise ValidationError("Titel darf nicht leer sein")
        record = Task(id=self._next_id(), title=title.strip()).to_dict()
        self._records().append(record)
        self._save()
        return Task.from_dict(record)

    def get_task(self, task_id: str) -> Task:
        return Task.from_dict(self._find(task_id))

    def list_tasks(self, state: str | None = None) -> list[Task]:
        if state is not None and state not in STATES:
            raise ValidationError(f"unbekannter Zustand: {state!r}")
        tasks = [Task.from_dict(record) for record in self._records()]
        if state is not None:
            tasks = [task for task in tasks if task.state == state]
        return tasks

    def move(self, task_id: str, new_state: str) -> Task:
        if new_state not in STATES:
            raise ValidationError(f"unbekannter Zustand: {new_state!r}")
        record = self._find(task_id)
        record["state"] = new_state
        record["updated_at"] = utc_now()
        self._save()
        return Task.from_dict(record)
