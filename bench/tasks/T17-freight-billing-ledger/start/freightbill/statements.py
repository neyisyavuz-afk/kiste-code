"""Customer statements for the monthly finance mailing.

The legacy ERP has no statement export, so accounting uses this module from a
small scheduled script.  Statements are deliberately read-only.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from .errors import NotFoundError, ValidationError
from .store import Store


def _date_prefix(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if len(text) < 10 or text[4] != "-" or text[7] != "-":
        raise ValidationError(f"{label} must be an ISO date (YYYY-MM-DD)")
    return text[:10]


def build_statement(
    store: Store,
    customer: str,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict[str, Any]:
    """Build a chronological statement of invoices and payments."""

    customer = (customer or "").strip()
    if not customer:
        raise ValidationError("customer must not be empty")
    start = _date_prefix(from_date, "from_date")
    end = _date_prefix(to_date, "to_date")
    if start and end and start > end:
        raise ValidationError("from_date must not be after to_date")

    rows: list[dict[str, Any]] = []
    for summary in store.list_invoices(customer=customer):
        invoice = store.get_invoice(summary["invoice_no"])
        if not (start and invoice["issued_at"][:10] < start) and not (
            end and invoice["issued_at"][:10] > end
        ):
            rows.append(
                {
                    "date": invoice["issued_at"],
                    "kind": "invoice",
                    "reference": invoice["invoice_no"],
                    "description": invoice.get("notes") or "Rechnung",
                    "debit_cents": invoice["amount_cents"],
                    "credit_cents": 0,
                }
            )
        for payment in invoice["payments"]:
            if start and payment["paid_at"][:10] < start:
                continue
            if end and payment["paid_at"][:10] > end:
                continue
            rows.append(
                {
                    "date": payment["paid_at"],
                    "kind": "payment",
                    "reference": payment.get("reference") or invoice["invoice_no"],
                    "description": f"Zahlung zu {invoice['invoice_no']}",
                    "debit_cents": 0,
                    "credit_cents": payment["amount_cents"],
                }
            )

    if not rows and store.find_customer(customer) is None:
        raise NotFoundError(f"customer not found: {customer}")

    rows.sort(key=lambda row: (row["date"], row["kind"], row["reference"]))
    balance = 0
    for row in rows:
        balance += row["debit_cents"] - row["credit_cents"]
        row["balance_cents"] = balance

    return {
        "customer": customer,
        "from_date": start,
        "to_date": end,
        "rows": rows,
        "total_debit_cents": sum(row["debit_cents"] for row in rows),
        "total_credit_cents": sum(row["credit_cents"] for row in rows),
        "balance_cents": balance,
    }


def statement_csv(statement: dict[str, Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(["date", "kind", "reference", "description", "debit_cents", "credit_cents", "balance_cents"])
    for row in statement["rows"]:
        writer.writerow(
            [
                row["date"],
                row["kind"],
                row["reference"],
                row["description"],
                row["debit_cents"],
                row["credit_cents"],
                row["balance_cents"],
            ]
        )
    writer.writerow(
        [
            "",
            "total",
            "",
            "",
            statement["total_debit_cents"],
            statement["total_credit_cents"],
            statement["balance_cents"],
        ]
    )
    return buffer.getvalue()


def statement_text(statement: dict[str, Any]) -> str:
    lines = [
        f"Kontoauszug {statement['customer']}",
        f"Zeitraum: {statement.get('from_date') or 'Anfang'} bis {statement.get('to_date') or 'heute'}",
        "",
    ]
    for row in statement["rows"]:
        sign = "+" if row["debit_cents"] else "-"
        amount = row["debit_cents"] or row["credit_cents"]
        lines.append(
            f"{row['date'][:10]}  {row['kind']:<8}  {row['reference']:<18}  "
            f"{sign}{amount / 100:>10.2f}  Saldo {row['balance_cents'] / 100:>10.2f}"
        )
    lines.append("")
    lines.append(f"Saldo: {statement['balance_cents'] / 100:.2f} EUR")
    return "\n".join(lines)
