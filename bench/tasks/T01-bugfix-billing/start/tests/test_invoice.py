"""Sichtbare Tests für die einfachen Rechenwege."""

from __future__ import annotations

from billing import build_invoice, format_cents, round_half_up


def order(**overrides):
    base = {
        "id": "A-1",
        "date": "2026-11-05",
        "discount_percent": 0,
        "coupon_cents": 0,
        "tax_rate_percent": 19,
        "lines": [{"sku": "X-1", "quantity": 2, "unit_price_cents": 1299}],
    }
    base.update(overrides)
    return base


def test_round_half_up_rounds_cent_fractions_up():
    assert round_half_up(1999 * 10, 100) == 200
    assert round_half_up(1994 * 10, 100) == 199
    assert round_half_up(5, 2) == 3


def test_plain_invoice_without_discounts():
    invoice = build_invoice(order())
    assert invoice.subtotal_cents == 2598
    assert invoice.discount_cents == 0
    assert invoice.net_cents == 2598
    assert invoice.tax_cents == 494
    assert invoice.gross_cents == 3092


def test_percentage_discount_only():
    invoice = build_invoice(order(lines=[{"sku": "X-1", "quantity": 1, "unit_price_cents": 1000}],
                                discount_percent=10))
    assert invoice.subtotal_cents == 1000
    assert invoice.discount_cents == 100
    assert invoice.net_cents == 900
    assert invoice.tax_cents == 171
    assert invoice.gross_cents == 1071


def test_fixed_coupon_only():
    invoice = build_invoice(
        order(
            lines=[{"sku": "X-1", "quantity": 1, "unit_price_cents": 5000}],
            coupon_cents=500,
        )
    )
    assert invoice.discount_cents == 0
    assert invoice.coupon_cents == 500
    assert invoice.net_cents == 4500
    assert invoice.tax_cents == 855
    assert invoice.gross_cents == 5355


def test_line_totals_are_exact():
    invoice = build_invoice(
        order(
            lines=[
                {"sku": "A", "quantity": 3, "unit_price_cents": 199},
                {"sku": "B", "quantity": 2, "unit_price_cents": 1250},
            ]
        )
    )
    assert [line.total_cents for line in invoice.lines] == [597, 2500]
    assert invoice.subtotal_cents == 3097


def test_format_cents():
    assert format_cents(0) == "0,00 €"
    assert format_cents(1234) == "12,34 €"
    assert format_cents(-5) == "-0,05 €"
