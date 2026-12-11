"""Validated bulk import for master data.

Dispatchers regularly receive a JSON bundle from the network planning team.
Imports are all-or-nothing: a typo in line 70 must not leave half a lane in the
database.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Hub, Route, Shipment, ValidationError
from .storage import DispatchStore


def load_bundle(path: str | Path) -> dict[str, Any]:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ValidationError(f"cannot read import file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("import must be a JSON object")
    return data


def parse_bundle(data: dict[str, Any]) -> tuple[list[Hub], list[Route], list[Shipment]]:
    if not isinstance(data, dict):
        raise ValidationError("import must be a JSON object")
    hubs = [Hub.from_dict(item) for item in data.get("hubs", [])]
    routes = [Route.from_dict(item) for item in data.get("routes", [])]
    shipments = [Shipment.from_dict(item) for item in data.get("shipments", [])]

    for label, items, key in (
        ("hub", hubs, "code"),
        ("route", routes, "route_id"),
        ("shipment", shipments, "id"),
    ):
        seen: set[str] = set()
        for item in items:
            value = getattr(item, key)
            if value in seen:
                raise ValidationError(f"duplicate {label} in import: {value}")
            seen.add(value)

    for route in routes:
        for endpoint in (route.origin, route.destination):
            if not isinstance(endpoint, str) or not endpoint:
                raise ValidationError(f"route {route.route_id} has an invalid endpoint")
    return hubs, routes, shipments


def import_bundle(store: DispatchStore, data: dict[str, Any]) -> dict[str, int]:
    """Validate and insert a bundle atomically."""
    hubs, routes, shipments = parse_bundle(data)

    existing_hubs = {hub.code for hub in store.list_hubs()}
    known_hubs = existing_hubs | {hub.code for hub in hubs}
    for hub in hubs:
        if hub.code in existing_hubs:
            raise ValidationError(f"hub already exists: {hub.code}")
    for route in routes:
        if store.get_route(route.route_id) is not None:
            raise ValidationError(f"route already exists: {route.route_id}")
        for endpoint in (route.origin, route.destination):
            if endpoint not in known_hubs:
                raise ValidationError(
                    f"route {route.route_id} references unknown hub {endpoint}"
                )
    for shipment in shipments:
        if store.get_shipment(shipment.id) is not None:
            raise ValidationError(f"shipment already exists: {shipment.id}")
        for endpoint in (shipment.origin, shipment.destination):
            if endpoint not in known_hubs:
                raise ValidationError(
                    f"shipment {shipment.id} references unknown hub {endpoint}"
                )

    with store.transaction() as connection:
        for hub in hubs:
            connection.execute(
                "INSERT INTO hubs(code, name, cutoff) VALUES(?, ?, ?)",
                (hub.code, hub.name, hub.cutoff.strftime("%H:%M")),
            )
        for route in routes:
            connection.execute(
                "INSERT INTO routes(route_id, origin, destination, depart_at, duration_min, "
                "capacity_kg, capacity_m3) VALUES(?, ?, ?, ?, ?, ?, ?)",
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
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
