"""Sichtbare Tests für Report und Kommandozeile."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from billing import build_invoice, monthly_report

ROOT = Path(__file__).resolve().parents[1]


def make_order(order_id: str, date: str, cents: int, rate: int = 19) -> dict:
    return {
        "id": order_id,
        "date": date,
        "discount_percent": 0,
        "coupon_cents": 0,
        "tax_rate_percent": rate,
        "lines": [{"sku": "X", "quantity": 1, "unit_price_cents": cents}],
    }


def test_report_matches_a_single_invoice():
    order = make_order("A-1", "2026-11-02", 1000)
    invoice = build_invoice(order)
    report = monthly_report([order], "2026-11")
    assert report.invoice_count == 1
    assert report.net_cents == invoice.net_cents
    assert report.tax_cents == invoice.tax_cents
    assert report.gross_cents == invoice.gross_cents


def test_report_ignores_other_months():
    report = monthly_report(
        [
            make_order("A-1", "2026-11-02", 1000),
            make_order("A-2", "2026-10-30", 5000),
        ],
        "2026-11",
    )
    assert report.invoice_count == 1
    assert report.net_cents == 1000


def test_cli_invoice_json():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "billing",
            "invoice",
            "examples/orders.json",
            "--id",
            "A-1002",
            "--json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["order_id"] == "A-1002"
    assert data["subtotal_cents"] == 1245
    assert data["gross_cents"] > data["net_cents"]


def test_cli_invalid_order_returns_error_code():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "billing",
            "invoice",
            "examples/orders.json",
            "--id",
            "DOES-NOT-EXIST",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "nicht gefunden" in result.stderr
