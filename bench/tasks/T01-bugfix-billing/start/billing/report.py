"""Monatsauswertung über Rechnungen."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .invoice import build_invoice
from .money import round_half_up


@dataclass(frozen=True)
class MonthlyReport:
    """Summen eines Abrechnungsmonats."""

    month: str
    invoice_count: int
    net_cents: int
    tax_cents: int
    gross_cents: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "invoice_count": self.invoice_count,
            "net_cents": self.net_cents,
            "tax_cents": self.tax_cents,
            "gross_cents": self.gross_cents,
        }


def monthly_report(orders: Iterable[Mapping[str, Any]], month: str) -> MonthlyReport:
    """Erzeuge den Report für alle Bestellungen im Monat ``YYYY-MM``."""

    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month muss die Form YYYY-MM haben")

    invoices = [
        build_invoice(order)
        for order in orders
        if str(order.get("date", "")).startswith(month)
    ]

    net = sum(invoice.net_cents for invoice in invoices)

    # Für die Steueranmeldung werden die Nettobeträge je Steuersatz gebündelt.
    net_by_rate: dict[int, int] = {}
    for invoice in invoices:
        net_by_rate[invoice.tax_rate_percent] = (
            net_by_rate.get(invoice.tax_rate_percent, 0) + invoice.net_cents
        )
    tax = sum(
        round_half_up(rate_net * rate, 100)
        for rate, rate_net in sorted(net_by_rate.items())
    )

    return MonthlyReport(
        month=month,
        invoice_count=len(invoices),
        net_cents=net,
        tax_cents=tax,
        gross_cents=net + tax,
    )
