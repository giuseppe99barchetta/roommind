"""Formulas of Adaptive Thermal Comfort."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from custom_components.roommind.control.adaptive_comfort import (
    EXPOSURE_DIFFUSE,
    EXPOSURE_UNKNOWN,
    OffsetState,
    Stabiliser,
    combine,
    exposure_factor,
    operative_drop,
    radiant_offset,
    solar_deficit,
    solar_offset,
    step,
)
from custom_components.roommind.control.solar import cloud_attenuation, estimate_solar_ghi, solar_position

LAT, LON = 44.5, 11.3
NOON = datetime(2026, 12, 17, 11, 15, tzinfo=UTC).timestamp()
TUNING = Stabiliser(tau_s=45 * 60, rate_k_per_h=0.5, deadband=0.1)


def wanted(cloud, *, orientations=(), shading=1.0, sensitivity=1.0, confidence=0.9, ts=NOON):
    clear = estimate_solar_ghi(LAT, LON, ts)
    elevation, azimuth = solar_position(LAT, LON, ts)
    return solar_offset(
        solar_deficit(clear, clear * cloud_attenuation(cloud)),
        exposure=exposure_factor(elevation, azimuth, list(orientations)),
        shading=shading,
        sensitivity=sensitivity,
        confidence=confidence,
    )


def run(state, minutes, *, solar=0.0, radiant=0.0, ceiling=5.0, limit=1.0, tuning=TUNING, dt=30.0):
    path = []
    for _ in range(int(minutes * 60 / dt)):
        state = step(state, solar=solar, radiant=radiant, solar_ceiling=ceiling, limit=limit, dt_s=dt, tuning=tuning)
        path.append(state.applied)
    return state, path


def test_winter_noon_values_the_constants_were_chosen_for():
    """A change of the constants or of the sky model must be a decision, not an accident."""
    assert estimate_solar_ghi(LAT, LON, NOON) == pytest.approx(265, abs=15)
    assert wanted(12) < 0.01
    assert 0.35 < wanted(100) < 0.5
    assert 0.6 < wanted(100, orientations=[180]) < 0.8


def test_the_offset_grows_with_the_clouds_without_a_threshold():
    values = [wanted(cloud) for cloud in range(0, 101)]
    assert values == sorted(values)
    assert values[0] == 0.0
    assert max(b - a for a, b in zip(values, values[1:], strict=False)) < 0.02


def test_a_room_misses_only_the_sun_it_would_see():
    assert wanted(100, orientations=[180]) > wanted(100) > wanted(100, orientations=[0]) > 0
    assert wanted(100, orientations=[0, 180]) == pytest.approx(
        (wanted(100, orientations=[0]) + wanted(100, orientations=[180])) / 2
    )
    assert wanted(100, shading=0.15) == pytest.approx(0.15 * wanted(100))
    assert exposure_factor(20, 180, []) == EXPOSURE_UNKNOWN
    assert exposure_factor(20, 180, [0.0]) == EXPOSURE_DIFFUSE


def test_dawn_is_continuous_and_the_night_is_zero():
    assert wanted(100, ts=NOON + 12 * 3600) == 0.0
    sunrise = [wanted(100, ts=NOON - 5 * 3600 + i * 300) for i in range(36)]
    assert sunrise[0] == 0.0 and sunrise[-1] > 0
    assert max(abs(b - a) for a, b in zip(sunrise, sunrise[1:], strict=False)) < 0.05


def test_a_measured_irradiance_may_miss_the_model_a_little():
    assert solar_deficit(300, 275, measured=True) == 0.0
    assert solar_deficit(300, 275) == 25
    assert solar_deficit(300, 500) == 0.0


def test_the_radiant_part_is_only_the_cold_beyond_an_ordinary_day():
    assert radiant_offset(20, 10, None, 1) == 0.0
    assert radiant_offset(20, 15, None, 1) == 0.0
    assert 0.1 < radiant_offset(20, 0, None, 1) < 0.3 < radiant_offset(20, -10, None, 1) < 0.5
    assert radiant_offset(20, None, None, 1) == 0.0
    assert radiant_offset(20, 10, 14.0, 1) > radiant_offset(20, 10, 18.0, 1) > 0
    assert operative_drop(20, None) is None
    assert operative_drop(20, 0) == pytest.approx(0.35)


def test_both_parts_together_count_the_overlap_once():
    assert combine(0.6, 0.0, 1.0) == 0.6
    assert combine(0.6, 0.2, 1.0) == pytest.approx(0.7)
    assert combine(0.9, 0.9, 1.0) == 1.0


def test_the_offset_follows_slowly_in_steps_and_stays_under_the_limit():
    state, path = run(OffsetState(), 300, solar=3.0)
    assert state.applied == 1.0 and max(path) == 1.0
    assert path[119] <= 0.5 + 1e-9  # one hour at 0.5 K per hour
    assert all(abs(b - a) < 0.11 for a, b in zip(path, path[1:], strict=False))


def test_fast_clouds_do_not_move_the_target_every_cycle():
    state, _ = run(OffsetState(), 240, solar=0.5)
    changes = 0
    for minute in range(120):
        before = state.applied
        state, _ = run(state, 1, solar=0.1 if minute % 10 < 5 else 0.9)
        changes += state.applied != before
    assert changes <= 2


def test_lost_data_lets_the_offset_fade():
    state, _ = run(OffsetState(), 240, solar=0.6)
    _, path = run(state, 240)
    assert path[0] == state.applied
    assert path == sorted(path, reverse=True)
    assert path[-1] == 0.0


def test_sunset_ends_the_solar_part_whatever_is_still_smoothed():
    state, _ = run(OffsetState(), 240, solar=0.6)
    assert run(state, 0.5, solar=0.6, ceiling=0.0)[0].applied == 0.0


def test_a_lower_limit_applies_at_once_and_zero_means_off():
    state, _ = run(OffsetState(), 300, solar=3.0)
    assert run(state, 0.5, solar=3.0, limit=0.4)[0].applied == 0.4
    assert run(state, 0.5, solar=3.0, limit=0.0)[0].applied == 0.0


@pytest.mark.parametrize("deadband", [0.1, 0.3, 0.5])
def test_small_changes_stay_inside_the_deadband(deadband):
    tuning = TUNING._replace(deadband=deadband)
    state, _ = run(OffsetState(), 300, solar=0.6, tuning=tuning)
    after, _ = run(state, 300, solar=state.solar - deadband * 0.8, tuning=tuning)
    assert after.applied == state.applied
