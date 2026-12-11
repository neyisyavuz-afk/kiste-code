"""Sichtbare Tests für Pipeline und CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ingest import IngestPipeline

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def test_pipeline_ingests_both_formats():
    pipeline = IngestPipeline()
    assert pipeline.ingest_file(SAMPLES / "contacts.csv") == 2
    assert pipeline.ingest_file(SAMPLES / "contacts.json") == 2
    summary = pipeline.summary()
    assert summary == {
        "count": 4,
        "unique_emails": 2,
        "domains": {"example.com": 2, "example.org": 2},
    }


def test_pipeline_rejects_unknown_extension(tmp_path):
    path = tmp_path / "data.txt"
    path.write_text("egal", encoding="utf-8")
    pipeline = IngestPipeline()
    try:
        pipeline.ingest_file(path)
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("ValueError erwartet")


def test_cli_dump_prints_one_json_record_per_line():
    result = subprocess.run(
        [sys.executable, "-m", "ingest", "dump", "samples/contacts.csv"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["email"] == "ada@example.com"


def test_cli_summary_json():
    result = subprocess.run(
        [sys.executable, "-m", "ingest", "summary", "samples/contacts.csv", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["count"] == 2
    assert summary["domains"] == {"example.com": 1, "example.org": 1}
