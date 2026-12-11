"""Command line interface for the Nordlicht freight billing tools."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Sequence

from . import __version__
from .errors import FreightbillError, NotFoundError
from .formatting import format_invoice, format_quote, format_report, invoice_table, table
from .rating import LegacyRatingError, available_accessorials, available_tariffs, rate_legacy
from .reports import outstanding_report
from .statements import build_statement, statement_csv, statement_text
from .store import Store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="freightbill",
        description="Nordlicht Logistik freight billing (legacy invoice tooling)",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("FREIGHTBILL_DB", "freightbill.db"),
        help="path to the SQLite database (default: %(default)s)",
    )
    parser.add_argument("--version", action="version", version=f"freightbill {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create or update the database schema")
    init.add_argument("--json", action="store_true", help="machine readable output")

    customer = sub.add_parser("customer", help="manage customers")
    customer_sub = customer.add_subparsers(dest="customer_command", required=True)
    customer_add = customer_sub.add_parser("add", help="add a customer")
    customer_add.add_argument("--name", required=True)
    customer_add.add_argument("--email")
    customer_add.add_argument("--json", action="store_true")
    customer_list = customer_sub.add_parser("list", help="list customers")
    customer_list.add_argument("--json", action="store_true")

    invoice = sub.add_parser("legacy-invoice", help="work with legacy invoices")
    invoice_sub = invoice.add_subparsers(dest="invoice_command", required=True)
    invoice_create = invoice_sub.add_parser("create", help="create a legacy invoice")
    invoice_create.add_argument("--invoice-no", required=True)
    invoice_create.add_argument("--customer", required=True)
    invoice_create.add_argument("--amount-cents", required=True, type=int)
    invoice_create.add_argument("--issued-at")
    invoice_create.add_argument(
        "--status", default="open", choices=["open", "partial", "paid", "void"]
    )
    invoice_create.add_argument("--paid-cents", type=int, default=0)
    invoice_create.add_argument("--notes")
    invoice_create.add_argument("--json", action="store_true")

    invoice_list = invoice_sub.add_parser("list", help="list legacy invoices")
    invoice_list.add_argument("--customer")
    invoice_list.add_argument("--status", choices=["open", "partial", "paid", "void"])
    invoice_list.add_argument("--json", action="store_true")

    invoice_show = invoice_sub.add_parser("show", help="show a legacy invoice")
    invoice_show.add_argument("invoice_no")
    invoice_show.add_argument("--json", action="store_true")

    payment = sub.add_parser("legacy-payment", help="record legacy payments")
    payment_sub = payment.add_subparsers(dest="payment_command", required=True)
    payment_add = payment_sub.add_parser("add", help="record a payment")
    payment_add.add_argument("--invoice-no", required=True)
    payment_add.add_argument("--amount-cents", required=True, type=int)
    payment_add.add_argument("--paid-at")
    payment_add.add_argument("--reference")
    payment_add.add_argument("--json", action="store_true")

    report = sub.add_parser("legacy-report", help="legacy finance reports")
    report_sub = report.add_subparsers(dest="report_command", required=True)
    report_outstanding = report_sub.add_parser("outstanding", help="open balances")
    report_outstanding.add_argument("--customer")
    report_outstanding.add_argument("--json", action="store_true")

    report_statement = report_sub.add_parser("statement", help="customer statement")
    report_statement.add_argument("--customer", required=True)
    report_statement.add_argument("--from-date")
    report_statement.add_argument("--to-date")
    report_statement.add_argument("--format", choices=["text", "csv", "json"], default="text")
    report_statement.add_argument("--json", action="store_true")

    quote = sub.add_parser("quote", help="rate a shipment with the legacy tariff")
    quote.add_argument("--weight-kg", required=True)
    quote.add_argument("--distance-km", required=True)
    quote.add_argument("--tariff", default="standard", choices=available_tariffs())
    quote.add_argument("--accessorial", action="append", default=[])
    quote.add_argument("--json", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        return _dispatch(args, store)
    except FreightbillError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("aborted", file=sys.stderr)
        return 130
    finally:
        store.close()


def _dispatch(args: argparse.Namespace, store: Store) -> int:
    if args.command == "init":
        store.initialize()
        if args.json:
            _json({"initialized": True, "database": args.db})
        else:
            print(f"initialized {args.db}")
        return 0

    if args.command == "customer":
        return _customer(args, store)

    if args.command == "legacy-invoice":
        return _invoice(args, store)

    if args.command == "legacy-payment":
        return _payment(args, store)

    if args.command == "legacy-report":
        store.require_initialized()
        if args.report_command == "outstanding":
            report = outstanding_report(store, args.customer)
            if args.json:
                _json(report)
            else:
                print(format_report(report))
            return 0
        if args.report_command == "statement":
            statement = build_statement(
                store,
                args.customer,
                from_date=args.from_date,
                to_date=args.to_date,
            )
            if args.json or args.format == "json":
                _json(statement)
            elif args.format == "csv":
                print(statement_csv(statement), end="")
            else:
                print(statement_text(statement))
            return 0

    if args.command == "quote":
        quote_result = rate_legacy(
            args.weight_kg,
            args.distance_km,
            tariff=args.tariff,
            accessorials=args.accessorial,
        )
        if args.json:
            _json(quote_result)
        else:
            print(format_quote(quote_result))
        return 0

    raise FreightbillError(f"unknown command: {args.command}")


def _customer(args: argparse.Namespace, store: Store) -> int:
    store.require_initialized()
    if args.customer_command == "add":
        item = store.add_customer(args.name, args.email)
        if args.json:
            _json(item)
        else:
            print(f"created customer {item['id']}: {item['name']}")
        return 0
    if args.customer_command == "list":
        items = store.list_customers()
        if args.json:
            _json({"customers": items})
        else:
            print(
                table(
                    ["ID", "Name", "E-Mail", "Created"],
                    [
                        [item["id"], item["name"], item["contact_email"] or "", item["created_at"]]
                        for item in items
                    ],
                )
            )
        return 0
    raise FreightbillError(f"unknown customer command: {args.customer_command}")


def _invoice(args: argparse.Namespace, store: Store) -> int:
    store.require_initialized()
    if args.invoice_command == "create":
        invoice = store.create_invoice(
            args.invoice_no,
            args.customer,
            args.amount_cents,
            issued_at=args.issued_at,
            status=args.status,
            notes=args.notes,
            paid_cents=args.paid_cents,
        )
        if args.json:
            _json(invoice)
        else:
            print(format_invoice(invoice))
        return 0
    if args.invoice_command == "list":
        items = store.list_invoices(customer=args.customer, status=args.status)
        if args.json:
            _json({"invoices": items})
        else:
            print(invoice_table(items))
        return 0
    if args.invoice_command == "show":
        invoice = store.get_invoice(args.invoice_no)
        if args.json:
            _json(invoice)
        else:
            print(format_invoice(invoice))
        return 0
    raise FreightbillError(f"unknown invoice command: {args.invoice_command}")


def _payment(args: argparse.Namespace, store: Store) -> int:
    store.require_initialized()
    if args.payment_command == "add":
        invoice = store.add_payment(
            args.invoice_no,
            args.amount_cents,
            paid_at=args.paid_at,
            reference=args.reference,
        )
        if args.json:
            _json(invoice)
        else:
            print(format_invoice(invoice))
        return 0
    raise FreightbillError(f"unknown payment command: {args.payment_command}")


def _json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=False))


if __name__ == "__main__":  # pragma: no cover - convenience for development
    raise SystemExit(main())
