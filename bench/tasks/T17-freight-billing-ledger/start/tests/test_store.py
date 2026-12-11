from __future__ import annotations

import sqlite3

import pytest

from freightbill.errors import ConflictError, NotFoundError, ValidationError
from freightbill.store import Store


def test_initialize_is_idempotent(tmp_path):
    db = tmp_path / "billing.db"
    with Store(db) as store:
        store.initialize()
        store.initialize()
        assert store.is_initialized()
        columns = {
            row["name"]
            for row in store.connect().execute("PRAGMA table_info(invoices)").fetchall()
        }
        assert {"invoice_no", "customer", "amount_cents", "paid_cents", "status"} <= columns


def test_create_invoice_and_read_it_back(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        invoice = store.create_invoice(
            "RE-2026-0100",
            "Hafenkante Handel GmbH",
            125000,
            issued_at="2026-11-20T08:00:00Z",
            notes="Sammelrechnung",
            lines=[{"description": "Transport", "quantity": 2, "unit_cents": 50000}],
        )
        assert invoice["invoice_no"] == "RE-2026-0100"
        assert invoice["amount_cents"] == 125000
        assert invoice["balance_cents"] == 125000
        assert invoice["status"] == "open"
        assert invoice["lines"][0]["amount_cents"] == 100000


def test_duplicate_invoice_number_is_rejected(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        store.create_invoice("RE-1", "Kunde", 1000)
        with pytest.raises(ConflictError):
            store.create_invoice("RE-1", "Kunde", 2000)


def test_payment_moves_invoice_to_partial_and_paid(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        store.create_invoice("RE-2", "Kunde", 10000)
        partial = store.add_payment("RE-2", 4000, paid_at="2026-11-21T09:00:00Z")
        assert partial["status"] == "partial"
        assert partial["paid_cents"] == 4000
        assert partial["balance_cents"] == 6000
        paid = store.add_payment("RE-2", 6000, paid_at="2026-11-22T09:00:00Z")
        assert paid["status"] == "paid"
        assert paid["balance_cents"] == 0
        assert len(paid["payments"]) == 2


def test_payment_above_balance_is_rejected(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        store.create_invoice("RE-3", "Kunde", 1000)
        with pytest.raises(ConflictError):
            store.add_payment("RE-3", 1001)


def test_unknown_invoice_raises_not_found(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        with pytest.raises(NotFoundError):
            store.get_invoice("RE-404")


def test_invalid_invoice_input_is_rejected(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        with pytest.raises(ValidationError):
            store.create_invoice("", "Kunde", 100)
        with pytest.raises(ValidationError):
            store.create_invoice("RE-4", "", 100)
        with pytest.raises(ValidationError):
            store.create_invoice("RE-4", "Kunde", -1)


def test_outstanding_filters_void_invoices(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        store.create_invoice("RE-5", "A", 10000)
        store.create_invoice("RE-6", "A", 5000, status="void")
        store.add_payment("RE-5", 2500)
        report = store.outstanding("A")
        assert report["invoice_count"] == 1
        assert report["total_cents"] == 10000
        assert report["paid_cents"] == 2500
        assert report["balance_cents"] == 7500


def test_list_invoices_filters_customer_and_status(tmp_path):
    with Store(tmp_path / "billing.db") as store:
        store.initialize()
        store.create_invoice("RE-7", "A", 1000)
        store.create_invoice("RE-8", "B", 2000)
        store.create_invoice("RE-9", "A", 3000, status="paid", paid_cents=3000)
        assert [item["invoice_no"] for item in store.list_invoices(customer="A")] == [
            "RE-7",
            "RE-9",
        ]
        assert [item["invoice_no"] for item in store.list_invoices(status="paid")] == ["RE-9"]


def test_foreign_key_prevents_orphan_payment(tmp_path):
    path = tmp_path / "billing.db"
    with Store(path) as store:
        store.initialize()
        store.connect().execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            store.connect().execute(
                "INSERT INTO payments(invoice_no, amount_cents, paid_at) "
                "VALUES('RE-missing', 100, '2026-01-01T00:00:00Z')"
            )
