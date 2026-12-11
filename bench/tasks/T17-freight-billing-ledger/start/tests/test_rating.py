from __future__ import annotations

import pytest

from freightbill.rating import LegacyRatingError, available_accessorials, rate_legacy


def test_standard_rating_breakdown():
    quote = rate_legacy(100, 200, tariff="standard")
    assert quote["base_cents"] == 1450
    assert quote["weight_cents"] == 900
    assert quote["distance_cents"] == 5600
    assert quote["accessorial_cents"] == 0
    assert quote["fuel_cents"] == 517
    assert quote["total_cents"] == 8467


def test_minimum_charge_is_applied():
    quote = rate_legacy(1, 1, tariff="standard")
    assert quote["total_cents"] == 3900
    assert quote["minimum_adjustment_cents"] > 0


def test_accessorials_are_added_before_fuel():
    quote = rate_legacy(100, 200, accessorials=["liftgate", "hazardous"])
    assert quote["accessorial_cents"] == 8300
    assert quote["total_cents"] > rate_legacy(100, 200)["total_cents"]


def test_invalid_values_are_rejected():
    with pytest.raises(LegacyRatingError):
        rate_legacy(0, 10)
    with pytest.raises(LegacyRatingError):
        rate_legacy(10, -1)
    with pytest.raises(LegacyRatingError):
        rate_legacy(10, 10, tariff="unbekannt")
    with pytest.raises(LegacyRatingError):
        rate_legacy(10, 10, accessorials=["gold"])


def test_available_codes_are_sorted():
    assert available_accessorials() == ["hazardous", "liftgate", "waiting"]
