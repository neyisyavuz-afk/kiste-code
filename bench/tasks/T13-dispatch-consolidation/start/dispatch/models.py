"""Domain objects for the Nordlicht dispatch tool.

The classes in this module are deliberately strict: import, planning and the
CLI all share the same validation so that a broken row cannot silently travel
through the system.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Iterable, Mapping

from .timeutil import (
    TimeFormatError,
    at_date,
    add_minutes,
    format_datetime,
    parse_date,
    parse_datetime,
    parse_time,
)

VALID_STATUSES = (
    "announced",
    "ready",
    "in_transit",
    "delivered",
    "cancelled",
)

PRIORITY_NAMES = {1: "express", 2: "standard", 3: "economy"}
PRIORITY_VALUES = {name: value for value, name in PRIORITY_NAMES.items()}


class ValidationError(ValueError):
    """Raised when operational data violates the domain contract."""


def _require_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer")
    return value


def _require_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field_name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError(f"{field_name} must be finite")
    return number


def _priority(value: Any) -> int:
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in PRIORITY_VALUES:
            return PRIORITY_VALUES[lowered]
        try:
            value = int(lowered)
        except ValueError as exc:
            raise ValidationError("priority must be 1, 2, 3 or a priority name") from exc
    priority = _require_int(value, "priority")
    if priority not in PRIORITY_NAMES:
        raise ValidationError("priority must be 1, 2 or 3")
    return priority


@dataclass(frozen=True)
class Hub:
    """A terminal with a latest inbound arrival ("Cutoff")."""

    code: str
    name: str
    cutoff: time

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", _require_text(self.code, "hub.code").upper())
        object.__setattr__(self, "name", _require_text(self.name, "hub.name"))
        object.__setattr__(self, "cutoff", parse_time(self.cutoff))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Hub":
        if not isinstance(data, Mapping):
            raise ValidationError("hub must be an object")
        return cls(
            code=data.get("code"),
            name=data.get("name"),
            cutoff=data.get("cutoff"),
        )

    def cutoff_at(self, day: date) -> datetime:
        return at_date(day, self.cutoff)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "name": self.name, "cutoff": self.cutoff.strftime("%H:%M")}


@dataclass(frozen=True)
class Route:
    """A scheduled linehaul departure between two hubs.

    One route describes one tour per operating day.  The planner may use it for
    several shipments, but never more than its weight/volume capacity.
    """

    route_id: str
    origin: str
    destination: str
    depart_at: time
    duration_min: int
    capacity_kg: int
    capacity_m3: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "route_id", _require_text(self.route_id, "route.route_id"))
        object.__setattr__(self, "origin", _require_text(self.origin, "route.origin").upper())
        object.__setattr__(
            self, "destination", _require_text(self.destination, "route.destination").upper()
        )
        if self.origin == self.destination:
            raise ValidationError("route origin and destination must differ")
        object.__setattr__(self, "depart_at", parse_time(self.depart_at))
        duration = _require_int(self.duration_min, "route.duration_min")
        if duration <= 0:
            raise ValidationError("route.duration_min must be positive")
        object.__setattr__(self, "duration_min", duration)
        capacity_kg = _require_int(self.capacity_kg, "route.capacity_kg")
        if capacity_kg <= 0:
            raise ValidationError("route.capacity_kg must be positive")
        object.__setattr__(self, "capacity_kg", capacity_kg)
        capacity_m3 = _require_number(self.capacity_m3, "route.capacity_m3")
        if capacity_m3 <= 0:
            raise ValidationError("route.capacity_m3 must be positive")
        object.__setattr__(self, "capacity_m3", round(capacity_m3, 3))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Route":
        if not isinstance(data, Mapping):
            raise ValidationError("route must be an object")
        return cls(
            route_id=data.get("route_id"),
            origin=data.get("origin"),
            destination=data.get("destination"),
            depart_at=data.get("depart_at"),
            duration_min=data.get("duration_min"),
            capacity_kg=data.get("capacity_kg"),
            capacity_m3=data.get("capacity_m3"),
        )

    def departure_at(self, day: date) -> datetime:
        return at_date(day, self.depart_at)

    def arrival_at(self, day: date) -> datetime:
        return add_minutes(self.departure_at(day), self.duration_min)

    def to_dict(self) -> dict[str, Any]:
        return {
            "route_id": self.route_id,
            "origin": self.origin,
            "destination": self.destination,
            "depart_at": self.depart_at.strftime("%H:%M"),
            "duration_min": self.duration_min,
            "capacity_kg": self.capacity_kg,
            "capacity_m3": round(self.capacity_m3, 3),
        }


@dataclass(frozen=True)
class Shipment:
    """One LTL shipment waiting for dispatch."""

    id: str
    customer: str
    origin: str
    destination: str
    weight_kg: int
    volume_m3: float
    ready_at: datetime
    due_at: datetime
    priority: int
    status: str = "ready"

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _require_text(self.id, "shipment.id"))
        object.__setattr__(self, "customer", _require_text(self.customer, "shipment.customer"))
        object.__setattr__(self, "origin", _require_text(self.origin, "shipment.origin").upper())
        object.__setattr__(
            self,
            "destination",
            _require_text(self.destination, "shipment.destination").upper(),
        )
        if self.origin == self.destination:
            raise ValidationError("shipment origin and destination must differ")
        weight = _require_int(self.weight_kg, "shipment.weight_kg")
        if weight <= 0:
            raise ValidationError("shipment.weight_kg must be positive")
        object.__setattr__(self, "weight_kg", weight)
        volume = _require_number(self.volume_m3, "shipment.volume_m3")
        if volume <= 0:
            raise ValidationError("shipment.volume_m3 must be positive")
        object.__setattr__(self, "volume_m3", round(volume, 3))
        ready = parse_datetime(self.ready_at)
        due = parse_datetime(self.due_at)
        if due <= ready:
            raise ValidationError("shipment.due_at must be after ready_at")
        object.__setattr__(self, "ready_at", ready)
        object.__setattr__(self, "due_at", due)
        object.__setattr__(self, "priority", _priority(self.priority))
        status = _require_text(self.status, "shipment.status").lower()
        if status not in VALID_STATUSES:
            raise ValidationError(f"shipment.status must be one of {', '.join(VALID_STATUSES)}")
        object.__setattr__(self, "status", status)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Shipment":
        if not isinstance(data, Mapping):
            raise ValidationError("shipment must be an object")
        return cls(
            id=data.get("id"),
            customer=data.get("customer"),
            origin=data.get("origin"),
            destination=data.get("destination"),
            weight_kg=data.get("weight_kg"),
            volume_m3=data.get("volume_m3"),
            ready_at=data.get("ready_at"),
            due_at=data.get("due_at"),
            priority=data.get("priority", 2),
            status=data.get("status", "ready"),
        )

    @property
    def priority_name(self) -> str:
        return PRIORITY_NAMES[self.priority]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "customer": self.customer,
            "origin": self.origin,
            "destination": self.destination,
            "weight_kg": self.weight_kg,
            "volume_m3": round(self.volume_m3, 3),
            "ready_at": format_datetime(self.ready_at),
            "due_at": format_datetime(self.due_at),
            "priority": self.priority,
            "status": self.status,
        }


@dataclass
class PlannedTour:
    """A scheduled route with the shipments assigned to it."""

    tour_id: str
    route_id: str
    origin: str
    destination: str
    depart_at: datetime
    arrive_at: datetime
    capacity_kg: int
    capacity_m3: float
    weight_kg: int = 0
    volume_m3: float = 0.0
    shipment_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tour_id": self.tour_id,
            "route_id": self.route_id,
            "origin": self.origin,
            "destination": self.destination,
            "depart_at": format_datetime(self.depart_at),
            "arrive_at": format_datetime(self.arrive_at),
            "capacity_kg": self.capacity_kg,
            "capacity_m3": round(self.capacity_m3, 3),
            "weight_kg": self.weight_kg,
            "volume_m3": round(self.volume_m3, 3),
            "shipment_ids": list(self.shipment_ids),
        }


@dataclass(frozen=True)
class UnassignedShipment:
    """A shipment that could not be placed, with a stable reason code."""

    shipment_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"shipment_id": self.shipment_id, "reason": self.reason}


@dataclass
class Plan:
    """The complete planning result for one operating day."""

    date: date
    tours: list[PlannedTour] = field(default_factory=list)
    unassigned: list[UnassignedShipment] = field(default_factory=list)

    def tour(self, tour_id: str) -> PlannedTour | None:
        for tour in self.tours:
            if tour.tour_id == tour_id:
                return tour
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "tours": [tour.to_dict() for tour in self.tours],
            "unassigned": [item.to_dict() for item in self.unassigned],
        }

    def assigned_shipment_ids(self) -> list[str]:
        result: list[str] = []
        for tour in self.tours:
            result.extend(tour.shipment_ids)
        return result


def ensure_unique(items: Iterable[Any], key: str, label: str) -> None:
    seen: set[str] = set()
    for item in items:
        value = getattr(item, key)
        if value in seen:
            raise ValidationError(f"duplicate {label}: {value}")
        seen.add(value)


__all__ = [
    "Hub",
    "Plan",
    "PlannedTour",
    "PRIORITY_NAMES",
    "Route",
    "Shipment",
    "UnassignedShipment",
    "VALID_STATUSES",
    "ValidationError",
    "ensure_unique",
]
