"""Zeit- und Zahlenhilfen für das kanonische EDI-Modell."""

from __future__ import annotations

from datetime import datetime, timezone

from .errors import ParseError, ValidationError


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return iso_utc(utcnow())


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def parse_compact_timestamp(value: str, *, field: str = "timestamp") -> datetime:
    """Liest ``YYYYMMDDHHMMSS`` und interpretiert den Wert als UTC."""
    if len(value) != 14 or not value.isdigit():
        raise ParseError(
            f"Zeitstempel muss YYYYMMDDHHMMSS sein, war {value!r}", field=field
        )
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ParseError(f"Ungültiger Zeitstempel {value!r}: {exc}", field=field) from exc


def parse_iso_datetime(value: str, *, field: str) -> datetime:
    if not value:
        raise ValidationError("Pflichtwert fehlt", field=field)
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValidationError(f"Ungültiger ISO-Zeitstempel {value!r}", field=field) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def normalize_iso_datetime(value: str, *, field: str) -> str:
    return parsed_to_iso(parse_iso_datetime(value, field=field))


def parsed_to_iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat()


def parse_decimal(value: str, *, field: str) -> float:
    if value is None or str(value).strip() == "":
        raise ValidationError("Pflichtwert fehlt", field=field)
    text = str(value).strip().replace(",", ".")
    try:
        number = float(text)
    except ValueError as exc:
        raise ValidationError(f"Keine Zahl: {value!r}", field=field) from exc
    if number != number or number in (float("inf"), float("-inf")):
        raise ValidationError(f"Keine endliche Zahl: {value!r}", field=field)
    return number


def parse_int(value: str, *, field: str) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"Keine Ganzzahl: {value!r}", field=field) from exc
