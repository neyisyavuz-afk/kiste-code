"""Sichtbare Tests für die Kommandozeile."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args: str):
    return subprocess.run(
        [sys.executable, "-m", "workflow", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_add_and_list_json(tmp_path):
    store = tmp_path / "tasks.json"
    add = run_cli("--store", str(store), "add", "Erste Aufgabe")
    assert add.returncode == 0, add.stderr
    assert add.stdout.strip() == "T-0001"

    listing = run_cli("--store", str(store), "list", "--json")
    assert listing.returncode == 0, listing.stderr
    data = json.loads(listing.stdout)
    assert data[0]["id"] == "T-0001"
    assert data[0]["state"] == "todo"


def test_cli_move_and_filter(tmp_path):
    store = tmp_path / "tasks.json"
    run_cli("--store", str(store), "add", "Erste Aufgabe")
    moved = run_cli("--store", str(store), "move", "T-0001", "doing")
    assert moved.returncode == 0, moved.stderr

    listing = run_cli("--store", str(store), "list", "--state", "doing", "--json")
    data = json.loads(listing.stdout)
    assert [task["id"] for task in data] == ["T-0001"]


def test_cli_unknown_task_returns_two(tmp_path):
    store = tmp_path / "tasks.json"
    result = run_cli("--store", str(store), "move", "T-9999", "doing")
    assert result.returncode == 2
    assert "Fehler" in result.stderr
