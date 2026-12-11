"""Kommandozeile für den Kontakt-Import."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .pipeline import IngestPipeline
from .readers import read_csv, read_json


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ingest")
    subparsers = parser.add_subparsers(dest="command", required=True)

    summary_parser = subparsers.add_parser("summary", help="Statistik anzeigen")
    summary_parser.add_argument("path")
    summary_parser.add_argument("--json", action="store_true", dest="as_json")

    dump_parser = subparsers.add_parser("dump", help="normalisierte Datensätze ausgeben")
    dump_parser.add_argument("path")

    return parser


def _format_summary(summary: dict) -> str:
    lines = [
        f"Datensätze: {summary['count']}",
        f"Eindeutige E-Mails: {summary['unique_emails']}",
        "Domains:",
    ]
    for domain, count in summary["domains"].items():
        lines.append(f"  {domain}: {count}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        suffix = Path(args.path).suffix.lower()
        if args.command == "dump":
            if suffix == ".csv":
                records = read_csv(args.path)
            elif suffix == ".json":
                records = read_json(args.path)
            else:
                raise ValueError(f"nicht unterstütztes Format: {suffix or '<ohne Endung>'}")
            for record in records:
                print(json.dumps(record, ensure_ascii=False))
        elif args.command == "summary":
            pipeline = IngestPipeline()
            pipeline.ingest_file(args.path)
            summary = pipeline.summary()
            if args.as_json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                print(_format_summary(summary))
        else:  # pragma: no cover - argparse erzwingt einen Unterbefehl
            parser.error("unbekannter Befehl")
    except (ValueError, OSError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
