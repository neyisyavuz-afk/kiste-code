"""Kommandozeile für Rechnungen und Monatsreports."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .invoice import build_invoice
from .money import format_cents
from .report import monthly_report


def _load_orders(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get("orders", [])
    if not isinstance(data, list):
        raise ValueError("JSON-Datei muss eine Liste von Bestellungen enthalten")
    return data


def _print_invoice(invoice: Any) -> None:
    print(f"Rechnung {invoice.order_id} ({invoice.date})")
    for line in invoice.lines:
        print(
            f"  {line.sku:<12} {line.quantity} x "
            f"{format_cents(line.unit_price_cents)} = {format_cents(line.total_cents)}"
        )
    print(f"Zwischensumme: {format_cents(invoice.subtotal_cents)}")
    print(f"Rabatt ({invoice.discount_percent} %): {format_cents(invoice.discount_cents)}")
    print(f"Gutschein: {format_cents(invoice.coupon_cents)}")
    print(f"Netto: {format_cents(invoice.net_cents)}")
    print(f"USt. ({invoice.tax_rate_percent} %): {format_cents(invoice.tax_cents)}")
    print(f"Gesamt: {format_cents(invoice.gross_cents)}")


def _print_report(report: Any) -> None:
    print(f"Monatsreport {report.month}")
    print(f"Rechnungen: {report.invoice_count}")
    print(f"Netto: {format_cents(report.net_cents)}")
    print(f"USt.: {format_cents(report.tax_cents)}")
    print(f"Gesamt: {format_cents(report.gross_cents)}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="billing")
    subparsers = parser.add_subparsers(dest="command", required=True)

    invoice_parser = subparsers.add_parser("invoice", help="eine Rechnung anzeigen")
    invoice_parser.add_argument("orders", help="JSON-Datei mit Bestellungen")
    invoice_parser.add_argument("--id", required=True, dest="order_id")
    invoice_parser.add_argument("--json", action="store_true", dest="as_json")

    report_parser = subparsers.add_parser("report", help="Monatsreport anzeigen")
    report_parser.add_argument("orders", help="JSON-Datei mit Bestellungen")
    report_parser.add_argument("--month", required=True)
    report_parser.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        orders = _load_orders(args.orders)
        if args.command == "invoice":
            match = next(
                (order for order in orders if str(order.get("id")) == args.order_id),
                None,
            )
            if match is None:
                print(f"Bestellung {args.order_id!r} nicht gefunden", file=sys.stderr)
                return 2
            invoice = build_invoice(match)
            if args.as_json:
                print(json.dumps(invoice.as_dict(), ensure_ascii=False, indent=2))
            else:
                _print_invoice(invoice)
        else:
            report = monthly_report(orders, args.month)
            if args.as_json:
                print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
            else:
                _print_report(report)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
