"""Hub cutoffs and load arithmetic.

Both the legacy grouping view and the nightly planner need the same answers to
two questions: "may this truck still arrive?" and "does this shipment still fit?".
Keep those rules here instead of scattering them through the CLI code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Iterable, Mapping

from .models import Hub, Route, Shipment


class CapacityError(ValueError):
    """Raised when a shipment would exceed a tour's weight or volume limit."""


@dataclass
class HubDirectory:
    hubs: Mapping[str, Hub]

    @classmethod
    def from_iterable(cls, hubs: Iterable[Hub]) -> "HubDirectory":
        return cls({hub.code: hub for hub in hubs})

    def get(self, code: str) -> Hub | None:
        return self.hubs.get(code.upper())

    def cutoff_at(self, code: str, day: date) -> datetime | None:
        hub = self.get(code)
        return hub.cutoff_at(day) if hub else None

    def accepts_arrival(self, code: str, arrival: datetime) -> bool:
        """True when the hub exists and the inbound arrival beats its cutoff."""
        cutoff = self.cutoff_at(code, arrival.date())
        return cutoff is not None and arrival <= cutoff


@dataclass
class TourLoad:
    """Mutable load of one tour, with weight/volume accounting in one place."""

    route: Route
    weight_kg: int = 0
    volume_m3: float = 0.0
    shipments: list[Shipment] = field(default_factory=list)

    @property
    def remaining_weight_kg(self) -> int:
        return self.route.capacity_kg - self.weight_kg

    @property
    def remaining_volume_m3(self) -> float:
        return round(self.route.capacity_m3 - self.volume_m3, 3)

    def fits(self, shipment: Shipment) -> bool:
        return (
            self.weight_kg + shipment.weight_kg <= self.route.capacity_kg
            and round(self.volume_m3 + shipment.volume_m3, 3) <= self.route.capacity_m3
        )

    def add(self, shipment: Shipment) -> None:
        if shipment.origin != self.route.origin or shipment.destination != self.route.destination:
            raise CapacityError("shipment does not belong to this route")
        if not self.fits(shipment):
            raise CapacityError(f"shipment {shipment.id} exceeds tour capacity")
        self.shipments.append(shipment)
        self.weight_kg += shipment.weight_kg
        self.volume_m3 = round(self.volume_m3 + shipment.volume_m3, 3)

    def add_all(self, shipments: Iterable[Shipment]) -> None:
        for shipment in shipments:
            self.add(shipment)

    def summary(self) -> dict[str, object]:
        return {
            "route_id": self.route.route_id,
            "weight_kg": self.weight_kg,
            "volume_m3": self.volume_m3,
            "remaining_weight_kg": self.remaining_weight_kg,
            "remaining_volume_m3": self.remaining_volume_m3,
        }


def sort_for_dispatch(shipments: Iterable[Shipment]) -> list[Shipment]:
    """The historical tie-break order: priority, then deadline, then id.

    The legacy planner used it only inside a destination group; the new planner
    applies the same stable ordering globally.
    """
    return sorted(shipments, key=lambda shipment: (shipment.priority, shipment.due_at, shipment.id))
