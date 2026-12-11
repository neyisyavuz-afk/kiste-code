"""Legacy tariff calculation used by the quote command.

These rates are deliberately kept simple.  They are the numbers that the
sales team has quoted from since 2022 and must not change silently when the
new ledger is introduced.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .errors import ValidationError
from .money import round_half_up

TARIFFS = {
    "standard": {
        "name": "Standard",
        "base_cents": 1450,
        "per_kg_cents": 9,
        "per_km_cents": 28,
        "fuel_pct": Decimal("6.5"),
        "minimum_cents": 3900,
    },
    "heavy": {
        "name": "Schwerlast",
        "base_cents": 3200,
        "per_kg_cents": 14,
        "per_km_cents": 44,
        "fuel_pct": Decimal("8.0"),
        "minimum_cents": 8500,
    },
    "express": {
        "name": "Express",
        "base_cents": 2900,
        "per_kg_cents": 12,
        "per_km_cents": 39,
        "fuel_pct": Decimal("7.0"),
        "minimum_cents": 6900,
    },
}

ACCESSORIALS = {
    "liftgate": 2400,
    "hazardous": 5900,
    "waiting": 1800,
}


class LegacyRatingError(ValidationError):
    """Raised when a legacy shipment cannot be quoted."""


def _decimal(value: object, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise LegacyRatingError(f"{label} is not a valid number") from exc
    if not number.is_finite() or number <= 0:
        raise LegacyRatingError(f"{label} must be greater than zero")
    return number


def rate_legacy(
    weight_kg: object,
    distance_km: object,
    *,
    tariff: str = "standard",
    accessorials: list[str] | None = None,
) -> dict[str, object]:
    """Rate a shipment with the legacy tariff table.

    Returns a breakdown in cents.  Fuel is charged on base, weight, distance
    and accessorials; the configured minimum is applied last.
    """

    if tariff not in TARIFFS:
        raise LegacyRatingError(f"unknown tariff: {tariff}")
    weight = _decimal(weight_kg, "weight")
    distance = _decimal(distance_km, "distance")
    card = TARIFFS[tariff]

    accessorial_cents = 0
    for code in accessorials or []:
        if code not in ACCESSORIALS:
            raise LegacyRatingError(f"unknown accessorial: {code}")
        accessorial_cents += ACCESSORIALS[code]

    base = int(card["base_cents"])
    weight_cents = round_half_up(weight * Decimal(int(card["per_kg_cents"])))
    distance_cents = round_half_up(distance * Decimal(int(card["per_km_cents"])))
    components = base + weight_cents + distance_cents + accessorial_cents
    fuel = round_half_up(Decimal(components) * Decimal(card["fuel_pct"]) / Decimal(100))
    rated = components + fuel
    minimum = int(card["minimum_cents"])
    minimum_adjustment = max(0, minimum - rated)

    return {
        "tariff": tariff,
        "tariff_name": card["name"],
        "base_cents": base,
        "weight_cents": weight_cents,
        "distance_cents": distance_cents,
        "accessorial_cents": accessorial_cents,
        "fuel_cents": fuel,
        "minimum_adjustment_cents": minimum_adjustment,
        "total_cents": max(minimum, rated),
    }


def available_tariffs() -> list[str]:
    return sorted(TARIFFS)


def available_accessorials() -> list[str]:
    return sorted(ACCESSORIALS)
