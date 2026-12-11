"""Preisberechnung für eine Bestellung.

Die Funktionen arbeiten ausschließlich mit ganzzahligen Centbeträgen. Jede
Bestellung wird als Ganzes gerundet; die einzelnen Zeilensummen bleiben exakt.
"""

from __future__ import annotations

from typing import Iterable

from .money import round_half_up


def line_total_cents(quantity: int, unit_price_cents: int) -> int:
    """Zeilensumme in Cent, exakt und ohne Zwischenrundung."""

    return quantity * unit_price_cents


def compute_totals(
    line_totals: Iterable[int],
    discount_percent: int,
    coupon_cents: int,
    tax_rate_percent: int,
) -> dict[str, int]:
    """Berechne Zwischensumme, Rabatte, Netto, Steuer und Brutto.

    Die übergebenen Zeilensummen sind bereits exakte Centbeträge.
    """

    subtotal = sum(line_totals)

    # Gutschein zuerst vom Warenkorb abziehen, danach den Prozentrabatt.
    after_coupon = max(0, subtotal - coupon_cents)
    discount = round_half_up(after_coupon * discount_percent, 100)
    net = after_coupon - discount

    tax = round_half_up(net * tax_rate_percent, 100)
    gross = net + tax

    return {
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "coupon_cents": min(coupon_cents, subtotal),
        "net_cents": net,
        "tax_cents": tax,
        "gross_cents": gross,
    }
