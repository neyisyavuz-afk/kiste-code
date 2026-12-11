"""Command line entry point for the contact importer."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from .parser import ContactsParseError, parse_file, parse_files


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="contacts",
        description="Read contact exports and print normalized contacts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse = subparsers.add_parser("parse", help="parse one contact file")
    parse.add_argument("file", type=Path, help="CSV, semicolon or TSV file")
    parse.add_argument("--json", action="store_true", help="print the complete result as JSON")

    merge = subparsers.add_parser("merge", help="parse and combine several contact files")
    merge.add_argument("files", nargs="+", type=Path, help="contact files in merge order")
    merge.add_argument("--json", action="store_true", help="print the merged result as JSON")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "parse":
            result = parse_file(args.file)
            payload = asdict(result)
        else:
            merged = parse_files(args.files)
            payload = asdict(merged)
    except ContactsParseError as exc:
        print(f"contacts: error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.command == "parse":
        print(f"contacts: {len(payload['contacts'])}")
        print(f"skipped: {len(payload['skipped'])}")
        print(f"warnings: {len(payload['warnings'])}")
        print(f"encoding: {payload['encoding']}")
        print(f"delimiter: {payload['delimiter']!r}")
    else:
        print(f"contacts: {len(payload['contacts'])}")
        print(f"skipped: {len(payload['skipped'])}")
        print(f"warnings: {len(payload['warnings'])}")
        print(f"files: {len(payload['files'])}")
    return 0
