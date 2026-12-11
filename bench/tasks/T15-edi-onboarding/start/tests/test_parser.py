from __future__ import annotations

from pathlib import Path

import pytest

from edix import ParseError, parse_v3
from edix.parser import detect_format

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_detects_and_parses_v3() -> None:
    text = read_fixture("v3_basic.edi")
    assert detect_format(text) == "3"
    parsed = parse_v3(text)
    assert parsed.format_version == "3"
    assert parsed.sender == "HANSA"
    assert parsed.receiver == "NORDLICHT"
    assert parsed.control_number == "CTRL-1001"
    assert parsed.occurred_at == "2026-01-15T08:30:00Z"
    assert len(parsed.messages) == 1
    shipment = parsed.messages[0].shipment
    assert shipment.shipment_id == "SHP-1001"
    assert shipment.customer == "KU-1001"
    assert shipment.origin == "Hamburg"
    assert shipment.destination == "Muenchen"
    assert shipment.weight_kg == 1250.5
    assert shipment.priority == 2
    assert [address.role for address in shipment.addresses] == ["O", "D"]


def test_crlf_is_accepted() -> None:
    text = read_fixture("v3_basic.edi").replace("\n", "\r\n")
    parsed = parse_v3(text)
    assert parsed.messages[0].shipment.shipment_id == "SHP-1001"


def test_missing_end_is_rejected() -> None:
    text = read_fixture("v3_basic.edi")
    text = "\n".join(line for line in text.splitlines() if "|END|" not in line)
    with pytest.raises(ParseError, match="END"):
        parse_v3(text)


def test_invalid_priority_is_rejected() -> None:
    text = read_fixture("v3_basic.edi").replace("|2|new", "|9|new")
    with pytest.raises(ParseError) as error:
        parse_v3(text)
    assert error.value.code == "validation"


def test_due_before_ready_is_rejected() -> None:
    text = read_fixture("v3_basic.edi").replace(
        "2026-01-17T17:00:00+01:00", "2026-01-15T07:00:00+01:00"
    )
    with pytest.raises(ParseError) as error:
        parse_v3(text)
    assert error.value.code == "validation"
