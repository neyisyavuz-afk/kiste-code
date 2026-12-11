from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "edix", *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_cli_import_and_reconcile(tmp_path: Path) -> None:
    db = tmp_path / "edix.db"
    imported = run_cli("import", str(FIXTURES / "v3_basic.edi"), "--db", str(db))
    assert imported.returncode == 0, imported.stderr
    payload = json.loads(imported.stdout)
    assert payload["status"] == "imported"
    assert payload["events_created"] == 1

    reconcile = run_cli("reconcile", "--db", str(db))
    assert reconcile.returncode == 0, reconcile.stderr
    summary = json.loads(reconcile.stdout)
    assert summary["events"] == 1
    assert summary["imports"]["imported"] == 1


def test_cli_duplicate_exits_zero(tmp_path: Path) -> None:
    db = tmp_path / "edix.db"
    assert run_cli("import", str(FIXTURES / "v3_basic.edi"), "--db", str(db)).returncode == 0
    duplicate = run_cli("import", str(FIXTURES / "v3_basic.edi"), "--db", str(db))
    assert duplicate.returncode == 0, duplicate.stderr
    assert json.loads(duplicate.stdout)["status"] == "duplicate"


def test_cli_missing_file_exits_two(tmp_path: Path) -> None:
    db = tmp_path / "edix.db"
    missing = run_cli("import", str(tmp_path / "fehlt.edi"), "--db", str(db))
    assert missing.returncode == 2
    assert json.loads(missing.stderr)["error"]
