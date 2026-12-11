"""Small money helpers.

All amounts in the database are integer euro cents.  The helpers in this
module deliberately avoid floats when parsing user input.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .errors import ValidationError

CENTS = Decimal("1")
EURO = Decimal("100")


def parse_amount_cents(value: str | int) -> int:
    """Parse an integer number of cents from a CLI value.

    Only whole cents are accepted.  A leading ``+`` is allowed because
    corrections are entered as signed values.
    """

    if isinstance(value, bool):
        raise ValidationError("amount must be a whole number of cents")
    if isinstance(value, int):
        return value
    text = (value or "").strip()
    if not text:
        raise ValidationError("amount must not be empty")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValidationError(f"invalid amount: {value!r}") from exc
    if number != number.to_integral_value():
        raise ValidationError("amount must be a whole number of cents")
    return int(number)


def parse_euro_cents(value: str | int | Decimal) -> int:
    """Parse a euro amount (``12.50``) into cents using half-up rounding."""

    if isinstance(value, int) and not isinstance(value, bool):
        # An integer euro amount is still euro, not cents.
        return int(Decimal(value) * EURO)
    text = str(value).strip().replace(",", ".")
    if not text:
        raise ValidationError("amount must not be empty")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValidationError(f"invalid euro amount: {value!r}") from exc
    if number < 0:
        raise ValidationError("amount must not be negative")
    cents = (number * EURO).quantize(CENTS, rounding=ROUND_HALF_UP)
    return int(cents)


def format_cents(cents: int, currency: str = "EUR") -> str:
    """Format cents for humans, e.g. ``1.234,56 EUR``."""

    sign = "-" if cents < 0 else ""
    absolute = abs(int(cents))
    euros, rest = divmod(absolute, 100)
    grouped = f"{euros:,}".replace(",", ".")
    return f"{sign}{grouped},{rest:02d} {currency}"


def round_half_up(value: Decimal) -> int:
    """Round a Decimal to whole cents using commercial rounding."""

    return int(value.quantize(CENTS, rounding=ROUND_HALF_UP))
