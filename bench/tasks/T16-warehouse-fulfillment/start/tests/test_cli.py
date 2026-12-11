from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_cli(db: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "warehouse", "--db", str(db), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_cli_fulfillment_flow(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.db"
    assert run_cli(db, "init").returncode == 0
    assert run_cli(db, "add-stock", "SKU-1", "10").returncode == 0
    added = run_cli(
        db,
        "add-shipment",
        "SHP-1",
        "--customer",
        "Kunde",
        "--priority",
        "2",
        "--due-at",
        "2026-12-20T17:00:00+01:00",
        "--line",
        "SKU-1:4",
    )
    assert added.returncode == 0, added.stderr
    shipment = json.loads(added.stdout)
    assert shipment["status"] == "open"

    reserved = run_cli(db, "reserve", "SHP-1")
    assert reserved.returncode == 0, reserved.stderr
    assert json.loads(reserved.stdout)["status"] == "active"

    claimed = run_cli(db, "claim", "--worker", "worker-1")
    assert claimed.returncode == 0, claimed.stderr
    task = json.loads(claimed.stdout)
    assert task["shipment_id"] == "SHP-1"
    assert task["lease_token"] >= 1

    picked = run_cli(
        db,
        "pick",
        str(task["task_id"]),
        "--worker",
        "worker-1",
        "--token",
        str(task["lease_token"]),
        "--qty",
        "SKU-1=4",
    )
    assert picked.returncode == 0, picked.stderr
    packed = run_cli(
        db,
        "pack",
        str(task["task_id"]),
        "--worker",
        "worker-1",
        "--token",
        str(task["lease_token"]),
    )
    assert packed.returncode == 0, packed.stderr
    assert json.loads(packed.stdout)["shipment_status"] == "fulfilled"

    stats = run_cli(db, "stats")
    assert stats.returncode == 0, stats.stderr
    summary = json.loads(stats.stdout)
    assert summary["shipments"]["fulfilled"] == 1
    assert summary["stock_units"] == 6


def test_cli_missing_stock_exits_one(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.db"
    run_cli(db, "add-shipment", "SHP-1", "--customer", "Kunde", "--priority", "2", "--due-at", "2026-12-20T17:00:00+01:00", "--line", "SKU-1:4")
    result = run_cli(db, "reserve", "SHP-1")
    assert result.returncode == 1
    assert json.loads(result.stderr)["error"]
