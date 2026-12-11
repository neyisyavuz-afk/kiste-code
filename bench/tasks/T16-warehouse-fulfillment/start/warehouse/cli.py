"""Kommandozeile für die Lagerabwicklung."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .errors import WarehouseError
from .service import WarehouseService


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _line(value: str) -> dict[str, object]:
    if ":" not in value:
        raise argparse.ArgumentTypeError("Linie muss SKU:MENGE sein")
    sku, quantity = value.rsplit(":", 1)
    try:
        amount = int(quantity)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Menge muss eine Ganzzahl sein") from exc
    return {"sku": sku, "quantity": amount}


def _quantity(value: str) -> tuple[str, int]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("Menge muss SKU=ANZAHL sein")
    sku, quantity = value.rsplit("=", 1)
    try:
        amount = int(quantity)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Anzahl muss eine Ganzzahl sein") from exc
    return sku, amount


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="warehouse")
    parser.add_argument("--db", required=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init")
    stock = subparsers.add_parser("add-stock")
    stock.add_argument("sku")
    stock.add_argument("quantity", type=int)
    stock.add_argument("--location", default="A-01")

    shipment = subparsers.add_parser("add-shipment")
    shipment.add_argument("shipment_id")
    shipment.add_argument("--customer", required=True)
    shipment.add_argument("--priority", type=int, required=True)
    shipment.add_argument("--due-at", required=True)
    shipment.add_argument("--line", action="append", type=_line, required=True)

    reserve = subparsers.add_parser("reserve")
    reserve.add_argument("shipment_id")
    reserve.add_argument("--ttl", type=float, default=300)

    claim = subparsers.add_parser("claim")
    claim.add_argument("--worker", required=True)
    claim.add_argument("--lease", type=float, default=60)

    pick = subparsers.add_parser("pick")
    pick.add_argument("task_id", type=int)
    pick.add_argument("--worker", required=True)
    pick.add_argument("--token", type=int, required=True)
    pick.add_argument("--qty", action="append", type=_quantity, required=True)

    pack = subparsers.add_parser("pack")
    pack.add_argument("task_id", type=int)
    pack.add_argument("--worker", required=True)
    pack.add_argument("--token", type=int, required=True)

    cancel = subparsers.add_parser("cancel")
    cancel.add_argument("shipment_id")
    subparsers.add_parser("recover")
    subparsers.add_parser("stats")
    show = subparsers.add_parser("show")
    show.add_argument("shipment_id")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    service = WarehouseService(args.db)
    try:
        if args.command == "init":
            _json({"ok": True})
            return 0
        if args.command == "add-stock":
            _json(service.add_stock(args.sku, args.quantity, location=args.location))
            return 0
        if args.command == "add-shipment":
            _json(
                service.add_shipment(
                    args.shipment_id,
                    customer=args.customer,
                    priority=args.priority,
                    due_at=args.due_at,
                    lines=args.line,
                )
            )
            return 0
        if args.command == "reserve":
            _json(service.reserve(args.shipment_id, ttl_seconds=args.ttl))
            return 0
        if args.command == "claim":
            task = service.claim(args.worker, lease_seconds=args.lease)
            _json(task)
            return 0
        if args.command == "pick":
            _json(
                service.pick(
                    args.task_id,
                    worker_id=args.worker,
                    token=args.token,
                    quantities=dict(args.qty),
                )
            )
            return 0
        if args.command == "pack":
            _json(service.pack(args.task_id, worker_id=args.worker, token=args.token))
            return 0
        if args.command == "cancel":
            _json(service.cancel(args.shipment_id))
            return 0
        if args.command == "recover":
            _json(service.recover_expired())
            return 0
        if args.command == "stats":
            _json(service.stats())
            return 0
        if args.command == "show":
            _json(service.get_shipment(args.shipment_id))
            return 0
    except WarehouseError as exc:
        print(
            json.dumps(
                {"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
