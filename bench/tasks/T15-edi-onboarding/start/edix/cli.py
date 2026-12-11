"""Kommandozeile für den EDI-Import."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .errors import EdiError
from .importer import EdiImporter
from .store import EdiStore


def _json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edix", description="Nordlicht Logistik EDI-Import"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    import_parser = subparsers.add_parser("import", help="EDI-Datei importieren")
    import_parser.add_argument("file")
    import_parser.add_argument("--db", required=True)
    import_parser.add_argument("--partner", default=None)

    reprocess_parser = subparsers.add_parser(
        "reprocess", help="Korrekturdatei für offene Quarantäne einspielen"
    )
    reprocess_parser.add_argument("file")
    reprocess_parser.add_argument("--db", required=True)
    reprocess_parser.add_argument("--partner", default=None)

    reconcile_parser = subparsers.add_parser(
        "reconcile", help="Import-, Ereignis- und Quarantänezahlen ausgeben"
    )
    reconcile_parser.add_argument("--db", required=True)

    quarantine_parser = subparsers.add_parser(
        "quarantine", help="Quarantäneeinträge anzeigen"
    )
    quarantine_sub = quarantine_parser.add_subparsers(dest="quarantine_command", required=True)
    list_parser = quarantine_sub.add_parser("list")
    list_parser.add_argument("--db", required=True)
    list_parser.add_argument("--all", action="store_true", dest="include_resolved")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "import":
            store = EdiStore(args.db)
            result = EdiImporter(store).import_file(args.file, partner=args.partner)
            _json(result.as_dict())
            return result.exit_code
        if args.command == "reprocess":
            store = EdiStore(args.db)
            result = EdiImporter(store).reprocess_file(
                args.file, partner=args.partner
            )
            _json(result.as_dict())
            return result.exit_code
        if args.command == "reconcile":
            store = EdiStore(args.db)
            _json(store.reconciliation())
            return 0
        if args.command == "quarantine" and args.quarantine_command == "list":
            store = EdiStore(args.db)
            status = None if args.include_resolved else "open"
            _json(store.list_quarantine(status=status))
            return 0
    except EdiError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
