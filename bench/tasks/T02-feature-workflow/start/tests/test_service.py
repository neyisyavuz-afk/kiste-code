"""Sichtbare Tests für die bestehende Aufgabenverwaltung."""

from __future__ import annotations

import json

import pytest

from workflow import JsonStore, TaskService, ValidationError


def service(tmp_path):
    return TaskService(JsonStore(tmp_path / "tasks.json"))


def test_add_and_list(tmp_path):
    svc = service(tmp_path)
    task = svc.add_task("  Login prüfen  ")
    assert task.id == "T-0001"
    assert task.title == "Login prüfen"
    assert task.state == "todo"

    tasks = svc.list_tasks()
    assert [item.id for item in tasks] == ["T-0001"]


def test_ids_increase_and_persist(tmp_path):
    path = tmp_path / "tasks.json"
    svc = TaskService(JsonStore(path))
    first = svc.add_task("Eins")
    second = svc.add_task("Zwei")
    assert (first.id, second.id) == ("T-0001", "T-0002")

    reloaded = TaskService(JsonStore(path))
    assert [task.id for task in reloaded.list_tasks()] == ["T-0001", "T-0002"]


def test_move_between_known_states(tmp_path):
    svc = service(tmp_path)
    task = svc.add_task("Eins")
    moved = svc.move(task.id, "doing")
    assert moved.state == "doing"
    assert svc.get_task(task.id).state == "doing"


def test_list_filters_by_state(tmp_path):
    svc = service(tmp_path)
    first = svc.add_task("Eins")
    svc.add_task("Zwei")
    svc.move(first.id, "doing")
    assert [task.title for task in svc.list_tasks(state="doing")] == ["Eins"]
    assert [task.title for task in svc.list_tasks(state="todo")] == ["Zwei"]


def test_unknown_state_is_rejected(tmp_path):
    svc = service(tmp_path)
    task = svc.add_task("Eins")
    with pytest.raises(ValueError):
        svc.move(task.id, "blocked")
    with pytest.raises(ValueError):
        svc.list_tasks(state="blocked")


def test_store_is_json_with_tasks_list(tmp_path):
    path = tmp_path / "tasks.json"
    svc = TaskService(JsonStore(path))
    svc.add_task("Eins")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data["tasks"], list)
    assert data["tasks"][0]["title"] == "Eins"
