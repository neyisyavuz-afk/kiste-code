from __future__ import annotations

import pytest

from freightbill.errors import NotFoundError, ValidationError
from freightbill.statements import build_statement, statement_csv, statement_text
from freightbill.store import Store


def seeded_store(tmp_path):
    store = Store(tmp_path / "billing.db")
    store.initialize()
    store.add_customer("Hafenkante Handel GmbH")
    store.create_invoice(
        "RE-20",
        "Hafenkante Handel GmbH",
        10000,
        issued_at="2026-11-01T08:00:00Z",
    )
    store.add_payment("RE-20", 4000, paid_at="2026-11-05T09:00:00Z", reference="SEPA-1")
    store.create_invoice(
        "RE-21",
        "Hafenkante Handel GmbH",
        7000,
        issued_at="2026-11-10T08:00:00Z",
    )
    return store


def test_statement_has_running_balance(tmp_path):
    store = seeded_store(tmp_path)
    statement = build_statement(store, "Hafenkante Handel GmbH")
    assert [row["reference"] for row in statement["rows"]] == ["RE-20", "SEPA-1", "RE-21"]
    assert [row["balance_cents"] for row in statement["rows"]] == [10000, 6000, 13000]
    assert statement["balance_cents"] == 13000


def test_statement_filters_by_date(tmp_path):
    store = seeded_store(tmp_path)
    statement = build_statement(
        store,
        "Hafenkante Handel GmbH",
        from_date="2026-11-04",
        to_date="2026-11-09",
    )
    assert [row["reference"] for row in statement["rows"]] == ["SEPA-1"]
    assert statement["balance_cents"] == -4000


def test_statement_rejects_inverted_range(tmp_path):
    store = seeded_store(tmp_path)
    with pytest.raises(ValidationError):
        build_statement(
            store,
            "Hafenkante Handel GmbH",
            from_date="2026-12-01",
            to_date="2026-11-01",
        )


def test_statement_unknown_customer(tmp_path):
    store = seeded_store(tmp_path)
    with pytest.raises(NotFoundError):
        build_statement(store, "Niemand")


def test_statement_export_formats(tmp_path):
    store = seeded_store(tmp_path)
    statement = build_statement(store, "Hafenkante Handel GmbH")
    csv_text = statement_csv(statement)
    assert "RE-20" in csv_text
    assert "total" in csv_text
    text = statement_text(statement)
    assert "Kontoauszug Hafenkante" in text
    assert "130.00 EUR" in text
