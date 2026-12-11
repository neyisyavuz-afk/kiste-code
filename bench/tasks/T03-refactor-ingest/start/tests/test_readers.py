"""Sichtbare Tests für CSV- und JSON-Reader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ingest import read_csv, read_json

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def test_read_csv_normalizes_known_fields():
    records = read_csv(SAMPLES / "contacts.csv")
    assert records == [
        {
            "email": "ada@example.com",
            "phone": "+49301234567",
            "date": "2026-11-03",
            "name": "Ada Lovelace",
        },
        {
            "email": "grace@example.org",
            "phone": "+493012345678",
            "date": "2026-11-04",
            "name": "Grace Hopper",
        },
    ]


def test_read_json_matches_csv_after_normalization():
    assert read_json(SAMPLES / "contacts.json") == read_csv(SAMPLES / "contacts.csv")


def test_csv_header_only_returns_empty_list(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("email,phone,date,name\n", encoding="utf-8")
    assert read_csv(path) == []


def test_json_empty_list_returns_empty_list(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text("[]", encoding="utf-8")
    assert read_json(path) == []


def test_invalid_email_is_rejected(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text(
        "email,phone,date,name\nungueltig,0301234567,2026-11-03,Test\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        read_csv(path)


def test_json_requires_a_list(tmp_path):
    path = tmp_path / "object.json"
    path.write_text(json.dumps({"email": "a@example.com"}), encoding="utf-8")
    with pytest.raises(ValueError):
        read_json(path)
