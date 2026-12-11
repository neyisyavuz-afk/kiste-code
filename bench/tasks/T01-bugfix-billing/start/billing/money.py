"""Hilfsfunktionen für ganzzahlige Geldbeträge."""

from __future__ import annotations


def round_half_up(numerator: int, denominator: int = 1) -> int:
    """Runde den Bruch ``numerator / denominator`` kaufmännisch auf ganze Cent.

    Bei genau einem halben Cent wird auf den betragsmäßig größeren Wert
    aufgerundet (2,5 -> 3, -2,5 -> -3).
    """

    if not isinstance(numerator, int) or isinstance(numerator, bool):
        raise TypeError("numerator muss int sein")
    if not isinstance(denominator, int) or isinstance(denominator, bool):
        raise TypeError("denominator muss int sein")
    if denominator <= 0:
        raise ValueError("denominator muss positiv sein")

    sign = -1 if numerator < 0 else 1
    quotient, remainder = divmod(abs(numerator), denominator)
    if remainder * 2 >= denominator:
        quotient += 1
    return sign * quotient


def format_cents(cents: int) -> str:
    """Formatiere Cent als deutschen Eurobetrag, z. B. ``1234`` -> ``12,34 €``."""

    if not isinstance(cents, int) or isinstance(cents, bool):
        raise TypeError("cents muss int sein")
    sign = "-" if cents < 0 else ""
    euros, rest = divmod(abs(cents), 100)
    return f"{sign}{euros},{rest:02d} €"
