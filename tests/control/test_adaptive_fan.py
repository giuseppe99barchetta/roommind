"""Tests for the pure adaptive heating fan selection."""

from __future__ import annotations

import pytest

from custom_components.roommind.control.adaptive_fan import HeatingTrend, choose_heating_fan_mode

SPEEDS = ["auto", "quiet", "low", "medium", "high", "turbo"]


def choose(gap, *, supported=None, demand=0.5, rise=None, previous=None):
    return choose_heating_fan_mode(
        SPEEDS if supported is None else supported,
        temperature=20 - gap,
        target=20,
        demand=demand,
        rise_per_hour=rise,
        previous=previous,
    )


@pytest.mark.parametrize(
    ("gap", "expected"),
    [(0.2, "quiet"), (0.7, "low"), (1.5, "medium"), (2.5, "high"), (3.5, "turbo")],
)
def test_speed_follows_external_temperature_error(gap, expected):
    assert choose(gap) == expected


def test_temperature_trend_and_mpc_demand_are_secondary():
    assert choose(2.1, demand=0.8, rise=1.5) == "medium"
    assert choose(1.7, demand=0.8, rise=0.0) == "high"
    assert choose(0.2, demand=1.0, rise=0.0) == "quiet"


def test_hysteresis_does_not_oscillate_near_threshold():
    assert choose(1.05, previous="low") == "low"
    assert choose(0.9, previous="medium") == "medium"
    assert choose(1.3, previous="low") == "medium"
    assert choose(0.7, previous="medium") == "low"


def test_only_known_supported_speeds_are_used():
    assert choose(3.5, supported=["auto", "low", "high"]) == "high"
    assert choose(0.2, supported=["auto", "low", "high"]) == "low"
    assert choose(2.5, supported=["auto", "vendor_special"]) is None
    assert choose(2.5, supported=["auto", "low"]) is None
    assert choose(2.5, supported=["ultra_low", "ultra_high"]) is None
    assert choose(float("nan")) is None


def test_room_trend_requires_five_minutes_and_resets_after_gap():
    trend = HeatingTrend()
    assert trend.update("bedroom", 100, 17.0) is None
    assert trend.update("bedroom", 399, 17.1) is None
    assert trend.update("bedroom", 400, 17.2) == pytest.approx(2.4)
    assert trend.update("bedroom", 500, 17.3) == pytest.approx(2.4)
    assert trend.update("bedroom", 1400, 17.3) is None
    trend.reset("bedroom")
    assert trend.update("bedroom", 1500, 17.3) is None
