"""Command line interface for the event report."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from .aggregate import aggregate_files


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="events",
        description="Aggregate JSONL event shards.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    report = subparsers.add_parser("report", help="print top users and actions")
    report.add_argument("files", nargs="+", type=Path, help="JSONL event files in order")
    report.add_argument("--top", type=int, default=10, help="number of entries (default: 10)")
    report.add_argument("--json", action="store_true", help="print JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        report = aggregate_files(args.files, top=args.top)
    except (OSError, ValueError) as exc:
        print(f"events: error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    else:
        print(
            f"events: {report.total_events} unique, "
            f"{report.duplicates} duplicate, {report.malformed} malformed"
        )
        print("top users:")
        for name, count in report.top_users:
            print(f"  {name}: {count}")
        print("top actions:")
        for name, count in report.top_actions:
            print(f"  {name}: {count}")
    return 0
