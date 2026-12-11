"""Command line interface for the dispatch desktop tooling.

The existing commands are used by the day shift.  New planning commands should
follow the same conventions: JSON on stdout, diagnostics on stderr, exit code 2
for bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import legacy
from .importer import import_bundle, load_bundle
from .models import ValidationError
from .seed import seed_store
from .storage import DispatchStore, StorageError
from .timeutil import TimeFormatError, parse_date


def _json_dump(data: Any) -> None:
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    text_rows = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in text_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    print("  ".join("-" * width for width in widths))
    for row in text_rows:
        print("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))


def _store_from_args(args: argparse.Namespace) -> DispatchStore:
    store = DispatchStore(args.db)
    store.initialize()
    return store


def cmd_init(args: argparse.Namespace) -> int:
    store = _store_from_args(args)
    try:
        result = seed_store(store) if args.demo else {"hubs": 0, "routes": 0, "shipments": 0}
        counts = store.counts()
    finally:
        store.close()
    payload = {"database": args.db, "seeded": result, "counts": counts}
    if args.json:
        _json_dump(payload)
    else:
        print(f"Datenbank: {args.db}")
        print(f"Stammdaten: {counts['hubs']} Hubs, {counts['routes']} Routen, "
              f"{counts['shipments']} Sendungen")
        if args.demo:
            print(f"Demo importiert: {result['hubs']} Hubs, {result['routes']} Routen, "
                  f"{result['shipments']} Sendungen")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    store = _store_from_args(args)
    try:
        result = import_bundle(store, load_bundle(args.file))
    finally:
        store.close()
    if args.json:
        _json_dump(result)
    else:
        print(f"Importiert: {result['hubs']} Hubs, {result['routes']} Routen, "
              f"{result['shipments']} Sendungen")
    return 0


def cmd_hubs(args: argparse.Namespace) -> int:
    store = _store_from_args(args)
    try:
        hubs = store.list_hubs()
        payload = [hub.to_dict() for hub in hubs]
    finally:
        store.close()
    if args.json:
        _json_dump(payload)
    else:
        _print_table(["Code", "Name", "Cutoff"], [[h.code, h.name, h.cutoff] for h in hubs])
    return 0


def cmd_routes(args: argparse.Namespace) -> int:
    store = _store_from_args(args)
    try:
        routes = store.list_routes()
        payload = [route.to_dict() for route in routes]
    finally:
        store.close()
    if args.json:
        _json_dump(payload)
    else:
        _print_table(
            ["Route", "Von", "Nach", "Ab", "Dauer", "kg", "m3"],
            [
                [
                    route.route_id,
                    route.origin,
                    route.destination,
                    route.depart_at.strftime("%H:%M"),
                    route.duration_min,
                    route.capacity_kg,
                    route.capacity_m3,
                ]
                for route in routes
            ],
        )
    return 0


def cmd_shipments(args: argparse.Namespace) -> int:
    store = _store_from_args(args)
    try:
        shipments = store.list_shipments(on_date=args.date, status=args.status)
        payload = [shipment.to_dict() for shipment in shipments]
    finally:
        store.close()
    if args.json:
        _json_dump(payload)
    else:
        _print_table(
            ["Sendung", "Kunde", "Von", "Nach", "kg", "m3", "Bereit", "Fällig", "Prio", "Status"],
            [
                [
                    shipment.id,
                    shipment.customer,
                    shipment.origin,
                    shipment.destination,
                    shipment.weight_kg,
                    shipment.volume_m3,
                    shipment.ready_at.strftime("%d.%m %H:%M"),
                    shipment.due_at.strftime("%d.%m %H:%M"),
                    shipment.priority,
                    shipment.status,
                ]
                for shipment in shipments
            ],
        )
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    day = parse_date(args.date)
    store = _store_from_args(args)
    try:
        plan = legacy.legacy_plan(store, day)
    finally:
        store.close()
    if args.json:
        _json_dump(plan)
    else:
        print(f"Legacy-Plan für {day.isoformat()}")
        for group in plan["groups"]:
            print(
                f"  {group['origin']} → {group['destination']}  "
                f"{group['depart_at']}  {len(group['shipment_ids'])} Sendungen  "
                f"{group['weight_kg']} kg"
            )
        for skipped in plan["skipped"]:
            print(f"  offen: {skipped['shipment_id']} ({skipped['reason']})", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dispatch",
        description="Nordlicht Logistik – Stammdaten und Tagesdisposition",
    )
    parser.add_argument(
        "--db",
        default="dispatch.db",
        help="Pfad zur SQLite-Datenbank (Default: dispatch.db)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Datenbank anlegen")
    init_parser.add_argument("--demo", action="store_true", help="Demo-Stammdaten laden")
    init_parser.add_argument("--json", action="store_true")
    init_parser.set_defaults(func=cmd_init)

    import_parser = subparsers.add_parser("import", help="JSON-Bundle importieren")
    import_parser.add_argument("file")
    import_parser.add_argument("--json", action="store_true")
    import_parser.set_defaults(func=cmd_import)

    hubs_parser = subparsers.add_parser("hubs", help="Hubs anzeigen")
    hubs_parser.add_argument("--json", action="store_true")
    hubs_parser.set_defaults(func=cmd_hubs)

    routes_parser = subparsers.add_parser("routes", help="Routen anzeigen")
    routes_parser.add_argument("--json", action="store_true")
    routes_parser.set_defaults(func=cmd_routes)

    shipments_parser = subparsers.add_parser("shipments", help="Sendungen anzeigen")
    shipments_parser.add_argument("--date", help="Betriebstag YYYY-MM-DD")
    shipments_parser.add_argument("--status")
    shipments_parser.add_argument("--json", action="store_true")
    shipments_parser.set_defaults(func=cmd_shipments)

    plan_parser = subparsers.add_parser("plan", help="Tagesplan erzeugen")
    plan_parser.add_argument("--date", required=True, help="Betriebstag YYYY-MM-DD")
    plan_parser.add_argument("--json", action="store_true")
    plan_parser.set_defaults(func=cmd_plan)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValidationError, TimeFormatError, StorageError, ValueError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
