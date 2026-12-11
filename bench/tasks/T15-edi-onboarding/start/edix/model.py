"""Kanonisches Ereignis- und Sendungsmodell.

Alle Partnerformate werden auf diese Strukturen abgebildet. Die Persistenz
speichert Ereignisse als JSON, damit das Modell unabhängig vom Eingabeformat
weiterentwickelt werden kann.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .errors import ValidationError
from .timeutil import normalize_iso_datetime, parse_iso_datetime, parse_decimal


@dataclass(frozen=True)
class Address:
    role: str
    name: str = ""
    street: str = ""
    city: str = ""
    country: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "role": self.role,
            "name": self.name,
            "street": self.street,
            "city": self.city,
            "country": self.country,
        }


@dataclass(frozen=True)
class Shipment:
    shipment_id: str
    customer: str
    origin: str
    destination: str
    weight_kg: float
    volume_m3: float
    ready_at: str
    due_at: str
    priority: int = 2
    status: str = "new"
    hub: str = ""
    references: dict[str, str] = field(default_factory=dict)
    addresses: tuple[Address, ...] = ()

    def validate(self) -> None:
        if not self.shipment_id.strip():
            raise ValidationError("Sendungsnummer fehlt", field="shipment_id")
        if not self.customer.strip():
            raise ValidationError("Kunde fehlt", field="customer")
        if not self.origin.strip():
            raise ValidationError("Startort fehlt", field="origin")
        if not self.destination.strip():
            raise ValidationError("Zielort fehlt", field="destination")
        if self.weight_kg <= 0:
            raise ValidationError("Gewicht muss größer als 0 sein", field="weight_kg")
        if self.volume_m3 < 0:
            raise ValidationError("Volumen darf nicht negativ sein", field="volume_m3")
        if self.priority not in (1, 2, 3):
            raise ValidationError("Priorität muss 1, 2 oder 3 sein", field="priority")
        if not self.status.strip():
            raise ValidationError("Status darf nicht leer sein", field="status")
        ready = parse_iso_datetime(self.ready_at, field="ready_at")
        due = parse_iso_datetime(self.due_at, field="due_at")
        if due < ready:
            raise ValidationError(
                "Fälligkeit liegt vor der Bereitstellung", field="due_at"
            )

    def with_normalized_times(self) -> "Shipment":
        return Shipment(
            shipment_id=self.shipment_id,
            customer=self.customer,
            origin=self.origin,
            destination=self.destination,
            weight_kg=self.weight_kg,
            volume_m3=self.volume_m3,
            ready_at=normalize_iso_datetime(self.ready_at, field="ready_at"),
            due_at=normalize_iso_datetime(self.due_at, field="due_at"),
            priority=self.priority,
            status=self.status,
            hub=self.hub,
            references=dict(self.references),
            addresses=self.addresses,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "shipment_id": self.shipment_id,
            "customer": self.customer,
            "origin": self.origin,
            "destination": self.destination,
            "weight_kg": self.weight_kg,
            "volume_m3": self.volume_m3,
            "ready_at": self.ready_at,
            "due_at": self.due_at,
            "priority": self.priority,
            "status": self.status,
            "hub": self.hub,
            "references": dict(self.references),
            "addresses": [address.as_dict() for address in self.addresses],
        }


@dataclass(frozen=True)
class ParsedMessage:
    message_number: str
    shipment: Shipment
    raw: str
    segment_count: int = 0


@dataclass(frozen=True)
class MessageError:
    message_number: str
    reason_code: str
    diagnostic: str
    raw_record: str = ""


@dataclass(frozen=True)
class ParseResult:
    format_version: str
    sender: str
    receiver: str
    control_number: str
    occurred_at: str
    messages: tuple[ParsedMessage, ...]
    errors: tuple[MessageError, ...] = ()
    source_name: str = ""


@dataclass(frozen=True)
class CanonicalEvent:
    event_type: str
    shipment_id: str
    occurred_at: str
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "shipment_id": self.shipment_id,
            "occurred_at": self.occurred_at,
            "payload": self.payload,
        }


def shipment_created_event(
    shipment: Shipment,
    *,
    partner: str,
    control_number: str,
    message_number: str,
    source_format: str,
    occurred_at: str,
    source_file: str,
) -> CanonicalEvent:
    payload = shipment.as_dict()
    payload.update(
        {
            "partner": partner,
            "control_number": control_number,
            "message_number": message_number,
            "source_format": source_format,
            "source_file": source_file,
        }
    )
    return CanonicalEvent(
        event_type="shipment.created",
        shipment_id=shipment.shipment_id,
        occurred_at=occurred_at,
        payload=payload,
    )
