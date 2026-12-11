"""Small date/time helpers shared by the dispatch modules.

The operational data uses local German time.  For the benchmark we keep all
timestamps naive (no timezone) so that comparisons stay simple and predictable.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta


class TimeFormatError(ValueError):
    """Raised when an operational timestamp cannot be parsed."""


def parse_date(value: str | date) -> date:
    """Parse an ISO date (``YYYY-MM-DD``) or pass a date through."""
    if isinstance(value, datetime):
        raise TimeFormatError("expected a date, got a datetime")
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or len(value) != 10:
        raise TimeFormatError(f"invalid date: {value!r}")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise TimeFormatError(f"invalid date: {value!r}") from exc
    if parsed.isoformat() != value:
        raise TimeFormatError(f"invalid date: {value!r}")
    return parsed


def parse_time(value: str | time) -> time:
    """Parse ``HH:MM`` or ``HH:MM:SS`` or pass a time through."""
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    if not isinstance(value, str):
        raise TimeFormatError(f"invalid time: {value!r}")
    parts = value.split(":")
    if len(parts) not in (2, 3):
        raise TimeFormatError(f"invalid time: {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        parsed = time(hour, minute, second)
    except (TypeError, ValueError) as exc:
        raise TimeFormatError(f"invalid time: {value!r}") from exc
    if parsed.hour != hour or parsed.minute != minute:
        raise TimeFormatError(f"invalid time: {value!r}")
    return parsed


def parse_datetime(value: str | datetime) -> datetime:
    """Parse an ISO datetime (seconds optional), dropping a UTC offset.

    Operational times come from the German dispatch system and are local.  A
    trailing ``Z``/offset is therefore rejected instead of silently shifted.
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise TimeFormatError("timezone-aware datetimes are not supported")
        return value
    if not isinstance(value, str):
        raise TimeFormatError(f"invalid datetime: {value!r}")
    text = value.strip()
    if text.endswith("Z") or "+" in text[10:]:
        raise TimeFormatError("timezone-aware datetimes are not supported")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TimeFormatError(f"invalid datetime: {value!r}") from exc
    if "T" not in text:
        raise TimeFormatError(f"invalid datetime: {value!r}")
    return parsed


def format_datetime(value: datetime) -> str:
    """Format a datetime for JSON output, preserving seconds if present."""
    if value.second or value.microsecond:
        return value.isoformat(timespec="seconds")
    return value.isoformat(timespec="minutes")


def at_date(day: date, clock: time) -> datetime:
    """Combine an operating day and a wall-clock time."""
    return datetime.combine(day, clock)


def add_minutes(value: datetime, minutes: int) -> datetime:
    return value + timedelta(minutes=minutes)


def minutes_since_midnight(value: datetime) -> int:
    return value.hour * 60 + value.minute
