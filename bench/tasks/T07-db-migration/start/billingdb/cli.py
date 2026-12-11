"""Command line interface for billing database maintenance."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .db import DatabaseError, current_version
from .migrations import LATEST_VERSION, MigrationError, migrate_database
from .report import build_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="billingdb",
        description="Inspect, migrate and report on billing SQLite databases.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    status = subparsers.add_parser("status", help="show the schema version")
    status.add_argument("--db", required=True, type=Path, help="path to the SQLite database")

    migrate = subparsers.add_parser("migrate", help="migrate the database to the latest schema")
    migrate.add_argument("--db", required=True, type=Path, help="path to the SQLite database")
    migrate.add_argument(
        "--to",
        type=int,
        default=LATEST_VERSION,
        help=f"target schema version (default: {LATEST_VERSION})",
    )

    report = subparsers.add_parser("report", help="show paid/open totals per customer")
    report.add_argument("--db", required=True, type=Path, help="path to the SQLite database")
    report.add_argument("--json", action="store_true", help="print the report as JSON")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            version = current_version(args.db)
            print(f"billingdb: schema version {version}")
            return 0

        if args.command == "migrate":
            report = migrate_database(args.db, target_version=args.to)
            if report["applied"]:
                print(
                    "billingdb: migrated "
                    f"{report['from_version']} -> {report['to_version']}"
                )
            else:
                print(f"billingdb: already at version {report['to_version']}")
            return 0

        if args.command == "report":
            report_data = build_report(args.db)
            if args.json:
                print(json.dumps(report_data, ensure_ascii=False, indent=2))
            else:
                print(f"schema version: {report_data['schema_version']}")
                for customer in report_data["customers"]:
                    print(
                        f"{customer['id']:>4}  {customer['name']:<30}  "
                        f"{customer['tier']:<8}  paid={customer['paid_cents']:>9}  "
                        f"open={customer['open_cents']:>9}"
                    )
                totals = report_data["totals"]
                print(f"total paid={totals['paid_cents']} open={totals['open_cents']}")
            return 0
    except (DatabaseError, MigrationError) as exc:
        print(f"billingdb: error: {exc}", file=sys.stderr)
        return 1

    parser.error(f"unknown command: {args.command}")
    return 2
