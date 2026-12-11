"""Legacy reporting helpers.

The operations team imports these functions from small scheduled scripts, so
their return shapes are kept stable.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .store import Store


def outstanding_report(store: Store, customer: str | None = None) -> dict[str, Any]:
    return store.outstanding(customer)


def customer_summary(store: Store) -> list[dict[str, Any]]:
    """Aggregate invoice totals and open balances by customer."""

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "customer": "",
            "invoice_count": 0,
            "total_cents": 0,
            "paid_cents": 0,
            "balance_cents": 0,
        }
    )
    for invoice in store.list_invoices():
        bucket = buckets[invoice["customer"]]
        bucket["customer"] = invoice["customer"]
        bucket["invoice_count"] += 1
        if invoice["status"] == "void":
            continue
        bucket["total_cents"] += invoice["amount_cents"]
        bucket["paid_cents"] += invoice["paid_cents"]
        bucket["balance_cents"] += invoice["amount_cents"] - invoice["paid_cents"]
    return [buckets[key] for key in sorted(buckets)]


def overdue_invoices(store: Store, as_of: str) -> list[dict[str, Any]]:
    """Return non-paid invoices issued on or before ``as_of``.

    The legacy tooling has no real due-date column, so the issuing date is
    used as a coarse indicator.  The new ledger introduces proper due dates.
    """

    result = []
    for invoice in store.list_invoices():
        if invoice["status"] in {"paid", "void"}:
            continue
        if invoice["issued_at"][:10] <= as_of[:10]:
            result.append(invoice)
    return result


def payment_mix(store: Store) -> dict[str, Any]:
    """Count payment references by prefix for the monthly finance review."""

    counts: dict[str, int] = defaultdict(int)
    amounts: dict[str, int] = defaultdict(int)
    for invoice in store.list_invoices():
        for payment in store.get_invoice(invoice["invoice_no"])["payments"]:
            reference = (payment.get("reference") or "unbekannt").split("-")[0].lower()
            counts[reference] += 1
            amounts[reference] += int(payment["amount_cents"])
    return {
        "counts": dict(sorted(counts.items())),
        "amounts": dict(sorted(amounts.items())),
    }
