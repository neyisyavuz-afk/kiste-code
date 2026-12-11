"""The old destination-grouping view.

This is the planner that runs in production today.  It was written when tours
were only a reporting convenience: it groups ready shipments by destination and
attaches the first departure of the day, without persisting anything.  The
nightly dispatchers have learned to work around its blind spots by hand.

Keep this module until the reporting screens have moved to the new plan format;
the replacement lives behind the ``plan`` command.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .hubs import sort_for_dispatch
from .models import Shipment, ValidationError
from .storage import DispatchStore
from .timeutil import format_datetime, parse_date


def _eligible_shipments(store: DispatchStore, plan_date: date) -> list[Shipment]:
    return [
        shipment
        for shipment in store.list_shipments(on_date=plan_date)
        if shipment.status == "ready"
    ]


def legacy_plan(store: DispatchStore, plan_date: str | date) -> dict[str, Any]:
    """Group ready shipments by lane and attach the first route of the day.

    Deliberately simple: no capacity check, no hub cutoff, no persistence.  The
    output shape is the one consumed by the old dispatch board.
    """
    day = parse_date(plan_date)
    shipments = _eligible_shipments(store, day)
    routes = store.list_routes()

    groups: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: list[dict[str, str]] = []

    for shipment in sort_for_dispatch(shipments):
        lane_routes = [
            route
            for route in routes
            if route.origin == shipment.origin and route.destination == shipment.destination
        ]
        if not lane_routes:
            skipped.append({"shipment_id": shipment.id, "reason": "no_route"})
            continue
        route = lane_routes[0]
        departure = route.departure_at(day)
        arrival = route.arrival_at(day)
        if departure < shipment.ready_at:
            skipped.append({"shipment_id": shipment.id, "reason": "not_ready"})
            continue
        if arrival > shipment.due_at:
            skipped.append({"shipment_id": shipment.id, "reason": "due_at"})
            continue
        key = (shipment.origin, shipment.destination)
        group = groups.setdefault(
            key,
            {
                "origin": shipment.origin,
                "destination": shipment.destination,
                "route_id": route.route_id,
                "depart_at": format_datetime(departure),
                "arrive_at": format_datetime(arrival),
                "shipment_ids": [],
                "weight_kg": 0,
                "volume_m3": 0.0,
            },
        )
        group["shipment_ids"].append(shipment.id)
        group["weight_kg"] += shipment.weight_kg
        group["volume_m3"] = round(group["volume_m3"] + shipment.volume_m3, 3)

    ordered_groups = [groups[key] for key in sorted(groups)]
    return {
        "date": day.isoformat(),
        "groups": ordered_groups,
        "skipped": skipped,
    }


def legacy_group_for(plan: dict[str, Any], destination: str) -> dict[str, Any] | None:
    """Small helper used by the dispatch board filter."""
    if not isinstance(plan, dict):
        raise ValidationError("plan must be an object")
    for group in plan.get("groups", []):
        if group.get("destination") == destination.upper():
            return group
    return None


def legacy_problems(plan: dict[str, Any]) -> list[str]:
    """Return human-readable consistency warnings for a legacy plan."""
    warnings: list[str] = []
    seen: set[str] = set()
    for group in plan.get("groups", []):
        if not group.get("shipment_ids"):
            warnings.append(f"empty group {group.get('route_id')}")
        for shipment_id in group.get("shipment_ids", []):
            if shipment_id in seen:
                warnings.append(f"shipment appears twice: {shipment_id}")
            seen.add(shipment_id)
    return warnings
