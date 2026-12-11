"""Kommandozeile für das Routing-Subsystem.

Beispiele:
    python -m bigrepo.routing.cli --store rules.json list
    python -m bigrepo.routing.cli --store rules.json resolve /api/users
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .engine import RoutingEngine
from .errors import RoutingError
from .store import RuleStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m bigrepo.routing.cli")
    parser.add_argument(
        "--store",
        default="rules.json",
        help="Pfad zur JSON-Regeldatei (Standard: rules.json)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    resolve = subparsers.add_parser("resolve", help="Handler für einen Pfad ermitteln")
    resolve.add_argument("path", help="Anzufragender Pfad")
    resolve.add_argument(
        "--default",
        default=None,
        help="Handler, der bei fehlender Übereinstimmung ausgegeben wird",
    )

    subparsers.add_parser("list", help="Regeln in Auswertungsreihenfolge ausgeben")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = RuleStore(args.store)

    try:
        engine = RoutingEngine(store.load())
        if args.command == "resolve":
            result = engine.resolve(args.path, default=args.default)
            if result is None:
                print(f"Kein Handler für {args.path}", file=sys.stderr)
                return 1
            print(result)
            return 0
        if args.command == "list":
            for rule in engine.rules():
                print(f"{rule.priority}\t{rule.rule_id}\t{rule.prefix}\t{rule.handler}")
            return 0
    except RoutingError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1

    print(f"Unbekannter Befehl: {args.command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
