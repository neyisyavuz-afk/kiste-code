"""Sichtbare Tests für die Gateway-CLI."""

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
        [sys.executable, "-m", "gateway", *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_decode_json_lines() -> None:
    result = run_cli("decode", "--json", str(FIXTURES / "mixed_v1_v2.bin"))
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line]
    assert len(lines) == 3
    frames = [json.loads(line) for line in lines]
    assert [frame["version"] for frame in frames] == [1, 2, 1]
    assert frames[1]["payload"]["device_id"] == "NL-TRAILER-12"


def test_decode_human_output() -> None:
    result = run_cli("decode", str(FIXTURES / "v1_position.bin"))
    assert result.returncode == 0, result.stderr
    assert "v1" in result.stdout
    assert "position" in result.stdout
    assert "NL-TR-07" in result.stdout


def test_decode_reports_bad_checksum() -> None:
    result = run_cli("decode", "--json", str(FIXTURES / "bad_v1_checksum.bin"))
    assert result.returncode == 2
    assert result.stderr.strip() != ""


def test_stats_json() -> None:
    result = run_cli("stats", "--json", str(FIXTURES / "mixed_v1_v2.bin"))
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    assert stats["frames_total"] == 3
    assert stats["frames_by_version"] == {"1": 2, "2": 1}
    assert stats["checksum_errors"] == 0
    assert stats["bytes_in"] == (FIXTURES / "mixed_v1_v2.bin").stat().st_size
