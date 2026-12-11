import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "dispatch", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def test_init_demo_and_hubs_json(tmp_path):
    db = tmp_path / "dispatch.db"
    init = run_cli("--db", str(db), "init", "--demo", "--json")
    assert init.returncode == 0, init.stderr
    payload = json.loads(init.stdout)
    assert payload["counts"]["hubs"] == 10
    assert payload["counts"]["shipments"] >= 20

    hubs = run_cli("--db", str(db), "hubs", "--json")
    assert hubs.returncode == 0, hubs.stderr
    assert {hub["code"] for hub in json.loads(hubs.stdout)} >= {"HAM", "BER", "MUC"}


def test_shipments_filter_and_plan_json(tmp_path):
    db = tmp_path / "dispatch.db"
    assert run_cli("--db", str(db), "init", "--demo").returncode == 0
    shipments = run_cli(
        "--db", str(db), "shipments", "--date", "2026-12-03", "--status", "ready", "--json"
    )
    assert shipments.returncode == 0, shipments.stderr
    payload = json.loads(shipments.stdout)
    assert payload
    assert all(item["status"] == "ready" for item in payload)

    plan = run_cli("--db", str(db), "plan", "--date", "2026-12-03", "--json")
    assert plan.returncode == 0, plan.stderr
    legacy_plan = json.loads(plan.stdout)
    assert legacy_plan["date"] == "2026-12-03"
    assert "groups" in legacy_plan


def test_invalid_date_exits_2(tmp_path):
    db = tmp_path / "dispatch.db"
    result = run_cli("--db", str(db), "plan", "--date", "03.12.2026", "--json")
    assert result.returncode == 2
    assert result.stderr


def test_invalid_import_is_rejected_without_partial_write(tmp_path):
    db = tmp_path / "dispatch.db"
    assert run_cli("--db", str(db), "init").returncode == 0
    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        json.dumps(
            {
                "hubs": [{"code": "HAM", "name": "Hamburg", "cutoff": "18:00"}],
                "routes": [
                    {
                        "route_id": "R-1",
                        "origin": "HAM",
                        "destination": "XXX",
                        "depart_at": "06:00",
                        "duration_min": 60,
                        "capacity_kg": 1000,
                        "capacity_m3": 10,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = run_cli("--db", str(db), "import", str(bundle), "--json")
    assert result.returncode == 2
    hubs = run_cli("--db", str(db), "hubs", "--json")
    assert json.loads(hubs.stdout) == []
