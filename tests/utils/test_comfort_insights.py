"""Tests for room comfort scoring and profile helpers."""

import subprocess
from pathlib import Path

import pytest

from custom_components.roommind.utils.comfort_insights import (
    ComfortHistory,
    ComfortHistorySummary,
    active_profile,
    calculate_comfort_score,
    comfort_data_quality,
    energy_suggestions,
)


def test_active_profile_uses_default_profile() -> None:
    profile = active_profile({"active_profile": "sleep"})

    assert profile is not None
    assert profile["heat_target"] == 19.5
    assert profile["fan_mode"] == "low"


def test_comfort_score_combines_temperature_humidity_and_window() -> None:
    result = calculate_comfort_score(
        current_temp=18.0,
        heat_target=21.0,
        cool_target=25.0,
        humidity=75.0,
        humidity_target=55.0,
        window_open=True,
        mold_risk_level="warning",
        anomalies=[{"type": "target_not_reached", "message": "x"}],
    )

    assert result["score"] < 40
    assert result["label"] == "poor"
    assert result["breakdown"] == {
        "temperature": {"penalty": 45, "status": "below_target"},
        "humidity": {"penalty": 25, "status": "above_target"},
        "window": {"penalty": 15, "status": "open"},
        "air_quality": {"penalty": 10, "status": "warning"},
        "anomalies": {"penalty": 5, "status": "active"},
    }


def test_comfort_score_penalises_damp_air_without_target_and_elevated_walls() -> None:
    kwargs = dict(current_temp=21.0, heat_target=21.0, cool_target=25.0, window_open=False, mold_risk_level="ok")
    damp = calculate_comfort_score(humidity=70.0, humidity_target=None, mold_surface_rh=71.0, **kwargs)
    assert damp["breakdown"]["humidity"] == {"penalty": 25, "status": "above_target"}
    assert damp["breakdown"]["air_quality"] == {"penalty": 5, "status": "elevated"}

    dry = calculate_comfort_score(humidity=58.0, humidity_target=None, mold_surface_rh=60.0, **kwargs)
    assert dry["score"] == 100


def test_comfort_score_counts_stale_air() -> None:
    kwargs = dict(
        current_temp=21.0, heat_target=21.0, cool_target=25.0, humidity=None, humidity_target=None, window_open=False
    )
    fresh = calculate_comfort_score(mold_risk_level="ok", **kwargs)
    assert fresh["breakdown"]["air_quality"] == {"penalty": 0, "status": "ok"}

    stale = calculate_comfort_score(mold_risk_level="ok", air_bad_reason="co2", **kwargs)
    assert stale["breakdown"]["air_quality"] == {"penalty": 10, "status": "stale_co2"}
    assert stale["score"] == fresh["score"] - 10

    # A mold risk keeps its status, the stale air adds to the penalty
    both = calculate_comfort_score(mold_risk_level="warning", air_bad_reason="voc", **kwargs)
    assert both["breakdown"]["air_quality"] == {"penalty": 20, "status": "warning"}


def test_energy_suggestions_are_based_on_available_data() -> None:
    suggestions = energy_suggestions(
        heating_minutes=500,
        cooling_minutes=0,
        target_error_c=2.0,
        has_power_sensor=False,
    )

    assert len(suggestions) == 3


def test_profile_targets_merge_room_overrides_and_keep_numbers_only() -> None:
    from custom_components.roommind.utils.comfort_insights import profile_targets

    targets = profile_targets({"comfort_profiles": {"away": {"heat_target": 16.0, "label": "Fuori"}}})

    assert set(targets) == {"work", "sleep", "guests", "away"}
    assert targets["away"] == {"heat_target": 16.0, "cool_target": 28.0, "humidity_target": 60.0}
    assert targets["work"] == {"heat_target": 21.0, "cool_target": 25.0, "humidity_target": 55.0}


def test_default_profiles_carry_no_display_labels() -> None:
    from custom_components.roommind.utils.comfort_insights import DEFAULT_PROFILES

    assert all("label" not in profile for profile in DEFAULT_PROFILES.values())


# --- P2: the last hours and how far the score can be trusted ---------------------------------

MIN = 60.0


def _history(temps, *, heat=21.0, cool=None, step=3.0, start=0.0):
    """One sample every `step` minutes; returns the history and the time after the last one."""
    history = ComfortHistory()
    t = start
    for temp in temps:
        history.add(t, temp, heat, cool)
        t += step * MIN
    return history, t


def test_time_outside_the_band_is_weighted_by_time():
    # 2 h at 19 °C (below 21 - 0.5), then 1 h on target
    history, now = _history([19.0] * 40 + [21.0] * 20)
    summary = history.summary(now)
    assert summary.minutes == pytest.approx(180)
    assert summary.outside_share == pytest.approx(2 / 3)


def test_inside_the_band_is_not_outside():
    history, now = _history([20.6, 21.0, 21.4] * 30, cool=25.0)
    assert history.summary(now).outside_share == 0.0


def test_above_the_cool_target_counts_too_and_missing_targets_do_not():
    history, now = _history([26.0] * 30, heat=None, cool=25.0)
    assert history.summary(now).outside_share == 1.0
    history, now = _history([26.0] * 30, heat=21.0, cool=None)  # heat-only room
    assert history.summary(now).outside_share == 0.0


def test_a_gap_counts_nowhere():
    history = ComfortHistory()
    history.add(0, 19.0, 21.0, None)  # cold, then nothing for an hour (window open)
    for i in range(20):
        history.add(70 * MIN + i * 3 * MIN, 21.0, 21.0, None)
    summary = history.summary(130 * MIN)
    assert summary.minutes == pytest.approx(10 + 60)  # the lone sample stands for 10 min only
    assert summary.outside_share == pytest.approx(10 / 70)


def test_samples_older_than_the_window_drop():
    history, now = _history([19.0] * 40 + [21.0] * 100)
    assert history.summary(now).outside_share == 0.0


def test_stability_starts_over_when_the_target_moves():
    history = ComfortHistory()
    t = 0.0
    for i in range(30):  # 90 min swinging ±1 K around 18
        history.add(t, 18.0 + (1 if i % 2 else -1), 18.0, None)
        t += 3 * MIN
    swinging = history.summary(t)
    assert swinging.stability_std == pytest.approx(1.0, abs=0.05)
    for _ in range(10):  # the schedule moves to 21: a new, steady window
        history.add(t, 21.0, 21.0, None)
        t += 3 * MIN
    steady = history.summary(t)
    assert steady.stability_minutes == pytest.approx(30)
    assert steady.stability_std == 0.0


_KW = dict(
    current_temp=21.0, heat_target=21.0, cool_target=25.0, humidity=None, humidity_target=None, window_open=False
)


def test_a_room_that_was_cold_for_hours_is_not_perfect_now():
    history = ComfortHistorySummary(minutes=180, outside_share=2 / 3, stability_minutes=180, stability_std=0.2)
    result = calculate_comfort_score(mold_risk_level="ok", history=history, **_KW)
    assert result["target"] == {"status": "reached", "distance": 0.0}
    assert result["breakdown"]["below_target"] == {"penalty": 13, "status": "often"}
    assert result["breakdown"]["stability"] == {"penalty": 0, "status": "stable"}
    assert result["score"] == 87


def test_swinging_temperature_costs_up_to_ten():
    history = ComfortHistorySummary(minutes=180, outside_share=0.0, stability_minutes=120, stability_std=1.5)
    result = calculate_comfort_score(mold_risk_level="ok", history=history, **_KW)
    assert result["breakdown"]["stability"] == {"penalty": 10, "status": "unstable"}
    assert result["breakdown"]["below_target"] == {"penalty": 0, "status": "ok"}
    assert result["factors"]["stability"] == 90


def test_saved_rows_restore_the_history_after_a_restart():
    now = 100_000.0
    rows = [
        {"timestamp": str(now - 4 * 3600), "room_temp": "15", "heat_target": "21", "cool_target": ""},  # too old
        *(
            {
                "timestamp": str(now - m * 60),
                "room_temp": "21",
                "heat_target": "21",
                "cool_target": "",
                "window_open": "",
            }
            for m in range(170, 0, -5)
        ),
        {"timestamp": str(now - 60), "room_temp": "10", "heat_target": "21", "window_open": "True"},  # window: skipped
    ]
    history = ComfortHistory()
    history.add(now, 21.0, 21.0, None)  # a live sample before the seed: kept, rows from then on dropped
    history.seed(rows, now)
    summary = history.summary(now)
    assert summary.minutes >= 165
    assert summary.outside_share == 0.0


def test_too_little_history_is_unknown_and_costs_nothing():
    history = ComfortHistorySummary(minutes=30, outside_share=1.0, stability_minutes=30, stability_std=3.0)
    result = calculate_comfort_score(mold_risk_level="ok", history=history, **_KW)
    assert result["breakdown"]["below_target"] == {"penalty": 0, "status": "unknown"}
    assert result["breakdown"]["stability"] == {"penalty": 0, "status": "unknown"}
    assert result["score"] == 100


def test_target_status_is_apart_from_the_score():
    below = calculate_comfort_score(mold_risk_level="ok", **{**_KW, "current_temp": 19.94})
    assert below["target"] == {"status": "below", "distance": 1.1}
    above = calculate_comfort_score(mold_risk_level="ok", **{**_KW, "current_temp": 26.0})
    assert above["target"]["status"] == "above"
    unknown = calculate_comfort_score(mold_risk_level="ok", **{**_KW, "current_temp": None})
    assert unknown["target"] == {"status": "unknown", "distance": None}
    assert "data_quality" not in unknown


@pytest.mark.parametrize(
    ("kwargs", "level", "reasons"),
    [
        ({}, "good", []),
        ({"current_temp": None}, "poor", ["no_temperature"]),
        ({"has_external_sensor": False}, "limited", ["device_sensor"]),
        ({"stale": True}, "limited", ["stale_sensor"]),
        ({"history_minutes": 20}, "limited", ["short_history"]),
        ({"history_minutes": 20, "counted": False}, "good", []),  # not meant to be at target: nothing missing
        ({"humidity": None}, "good", ["no_humidity"]),
        (
            {"has_external_sensor": False, "stale": True, "humidity": None},
            "limited",  # the humidity sensor alone does not make a room's data limited
            ["device_sensor", "stale_sensor", "no_humidity"],
        ),
    ],
)
def test_data_quality(kwargs, level, reasons):
    base = dict(
        current_temp=21.0, has_external_sensor=True, stale=False, counted=True, history_minutes=120, humidity=50.0
    )
    quality = comfort_data_quality(**{**base, **kwargs})
    assert quality == {"level": level, "reasons": reasons}


def test_the_score_carries_its_data_quality():
    quality = {"level": "limited", "reasons": ["device_sensor"]}
    assert calculate_comfort_score(mold_risk_level="ok", data_quality=quality, **_KW)["data_quality"] == quality


_CASES = [
    dict(_KW, mold_risk_level="ok"),
    dict(_KW, current_temp=18.0, humidity=75.0, humidity_target=55.0, window_open=True, mold_risk_level="warning"),
    dict(_KW, current_temp=None, humidity=70.0, mold_risk_level="critical", air_bad_reason="voc"),
    dict(_KW, current_temp=27.3, mold_risk_level=None, mold_surface_rh=80.0, anomalies=[{"type": "a", "message": ""}]),
]


def test_without_history_the_score_is_the_released_one():
    """Old vs new on the same inputs: score, label, factors and breakdown unchanged."""
    repo = Path(__file__).resolve().parents[2]
    source = subprocess.run(
        ["git", "show", "b01b1453:custom_components/roommind/utils/comfort_insights.py"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if source.returncode != 0:
        pytest.skip("base commit not in this checkout")
    namespace: dict = {}
    code = source.stdout.replace(
        "from ..const import MOLD_SURFACE_RH_EARLY",
        "from custom_components.roommind.const import MOLD_SURFACE_RH_EARLY",
    )
    exec(compile(code, "comfort_insights_old", "exec"), namespace)  # noqa: S102
    for case in _CASES:
        old = namespace["calculate_comfort_score"](**case)
        new = calculate_comfort_score(**case)
        assert {k: new[k] for k in old} == old
        assert set(new) - set(old) == {"target"}


def test_a_room_without_any_target_reaches_nothing():
    result = calculate_comfort_score(mold_risk_level="ok", **{**_KW, "heat_target": None, "cool_target": None})
    assert result["target"] == {"status": "unknown", "distance": None}
    assert result["breakdown"]["temperature"] == {"penalty": 0, "status": "on_target"}  # unchanged


def test_a_gap_starts_the_stability_window_over():
    """The window was open an hour: the warm-up afterwards is below target, not unstable."""
    history = ComfortHistory()
    for i in range(20):
        history.add(i * 3 * MIN, 21.0, 21.0, None)
    start = 20 * 3 * MIN + 60 * MIN
    for i in range(25):
        history.add(start + i * 3 * MIN, 17.0 + min(4.0, i * 0.4), 21.0, None)
    summary = history.summary(start + 25 * 3 * MIN)
    assert summary.stability_minutes == pytest.approx(75)
