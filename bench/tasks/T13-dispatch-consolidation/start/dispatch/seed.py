"""Demo master data for local development and the README screenshots."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Hub, Route, Shipment, ValidationError
from .storage import DispatchStore

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "seed.json"


def load_seed(path: str | Path | None = None) -> dict[str, Any]:
    source = Path(path) if path else SEED_PATH
    try:
        with source.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ValidationError(f"cannot read seed data: {source}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid seed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("seed data must be an object")
    return data


def parse_seed(data: dict[str, Any]) -> tuple[list[Hub], list[Route], list[Shipment]]:
    if not isinstance(data, dict):
        raise ValidationError("seed data must be an object")
    hubs = [Hub.from_dict(item) for item in data.get("hubs", [])]
    routes = [Route.from_dict(item) for item in data.get("routes", [])]
    shipments = [Shipment.from_dict(item) for item in data.get("shipments", [])]
    return hubs, routes, shipments


def seed_store(store: DispatchStore, path: str | Path | None = None) -> dict[str, int]:
    """Insert or refresh the demo master data.

    The operation is safe to repeat: hub, route and shipment keys are upserted
    instead of duplicated.
    """
    hubs, routes, shipments = parse_seed(load_seed(path))
    with store.transaction() as connection:
        for hub in hubs:
            connection.execute(
                "INSERT INTO hubs(code, name, cutoff) VALUES(?, ?, ?) "
                "ON CONFLICT(code) DO UPDATE SET name=excluded.name, cutoff=excluded.cutoff",
                (hub.code, hub.name, hub.cutoff.strftime("%H:%M")),
            )
        for route in routes:
            connection.execute(
                "INSERT INTO routes(route_id, origin, destination, depart_at, duration_min, "
                "capacity_kg, capacity_m3) VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(route_id) DO UPDATE SET origin=excluded.origin, "
                "destination=excluded.destination, depart_at=excluded.depart_at, "
                "duration_min=excluded.duration_min, capacity_kg=excluded.capacity_kg, "
                "capacity_m3=excluded.capacity_m3",
                (
                    route.route_id,
                    route.origin,
                    route.destination,
                    route.depart_at.strftime("%H:%M"),
                    route.duration_min,
                    route.capacity_kg,
                    route.capacity_m3,
                ),
            )
        for shipment in shipments:
            connection.execute(
                "INSERT INTO shipments(id, customer, origin, destination, weight_kg, "
                "volume_m3, ready_at, due_at, priority, status) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET customer=excluded.customer, "
                "origin=excluded.origin, destination=excluded.destination, "
                "weight_kg=excluded.weight_kg, volume_m3=excluded.volume_m3, "
                "ready_at=excluded.ready_at, due_at=excluded.due_at, "
                "priority=excluded.priority, status=excluded.status",
                (
                    shipment.id,
                    shipment.customer,
                    shipment.origin,
                    shipment.destination,
                    shipment.weight_kg,
                    shipment.volume_m3,
                    shipment.ready_at.isoformat(sep="T", timespec="minutes"),
                    shipment.due_at.isoformat(sep="T", timespec="minutes"),
                    shipment.priority,
                    shipment.status,
                ),
            )
    return {"hubs": len(hubs), "routes": len(routes), "shipments": len(shipments)}
