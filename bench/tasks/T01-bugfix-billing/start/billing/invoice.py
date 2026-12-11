"""Rechnungsdatensätze und ihre Erzeugung aus Bestelldaten."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .pricing import compute_totals, line_total_cents


@dataclass(frozen=True)
class InvoiceLine:
    """Eine Position auf der Rechnung."""

    sku: str
    quantity: int
    unit_price_cents: int
    total_cents: int


@dataclass(frozen=True)
class Invoice:
    """Eine fertig berechnete Rechnung."""

    order_id: str
    date: str
    lines: tuple[InvoiceLine, ...]
    discount_percent: int
    coupon_cents: int
    tax_rate_percent: int
    subtotal_cents: int
    discount_cents: int
    net_cents: int
    tax_cents: int
    gross_cents: int

    def as_dict(self) -> dict[str, Any]:
        """Serialisierung für CLI und Report."""

        return {
            "order_id": self.order_id,
            "date": self.date,
            "discount_percent": self.discount_percent,
            "coupon_cents": self.coupon_cents,
            "tax_rate_percent": self.tax_rate_percent,
            "subtotal_cents": self.subtotal_cents,
            "discount_cents": self.discount_cents,
            "net_cents": self.net_cents,
            "tax_cents": self.tax_cents,
            "gross_cents": self.gross_cents,
            "lines": [
                {
                    "sku": line.sku,
                    "quantity": line.quantity,
                    "unit_price_cents": line.unit_price_cents,
                    "total_cents": line.total_cents,
                }
                for line in self.lines
            ],
        }


def _validate_order(order: Mapping[str, Any]) -> None:
    if not isinstance(order, Mapping):
        raise ValueError("Bestellung muss ein Mapping sein")
    for key in ("id", "date", "lines"):
        if key not in order:
            raise ValueError(f"Bestellung ohne Pflichtfeld {key!r}")
    if not order["lines"]:
        raise ValueError("Bestellung ohne Positionen")


def build_invoice(order: Mapping[str, Any]) -> Invoice:
    """Baue aus einer rohen Bestellung eine :class:`Invoice`."""

    _validate_order(order)

    lines: list[InvoiceLine] = []
    for raw_line in order["lines"]:
        quantity = raw_line["quantity"]
        unit_price = raw_line["unit_price_cents"]
        lines.append(
            InvoiceLine(
                sku=str(raw_line["sku"]),
                quantity=quantity,
                unit_price_cents=unit_price,
                total_cents=line_total_cents(quantity, unit_price),
            )
        )

    totals = compute_totals(
        (line.total_cents for line in lines),
        order.get("discount_percent", 0),
        order.get("coupon_cents", 0),
        order.get("tax_rate_percent", 0),
    )

    return Invoice(
        order_id=str(order["id"]),
        date=str(order["date"]),
        lines=tuple(lines),
        discount_percent=order.get("discount_percent", 0),
        coupon_cents=totals["coupon_cents"],
        tax_rate_percent=order.get("tax_rate_percent", 0),
        subtotal_cents=totals["subtotal_cents"],
        discount_cents=totals["discount_cents"],
        net_cents=totals["net_cents"],
        tax_cents=totals["tax_cents"],
        gross_cents=totals["gross_cents"],
    )
