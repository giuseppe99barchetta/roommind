"""Learned AC sensor offset (device reading - room sensor), ported from upstream #461 (state names instead of hvac_action)."""

from __future__ import annotations

import pytest

from custom_components.roommind.const import HEAD_OFFSET_MIN_SAMPLES, HEAD_OFFSET_SETTLE_S
from custom_components.roommind.managers.head_offset_tracker import HeadOffsetTracker

AC = "climate.ac"


def feed(tracker, state, device, room, *, start=0.0, n=HEAD_OFFSET_MIN_SAMPLES, step=30.0):
    """One settle period in *state*, then *n* readings 30 s apart; returns the time after the last."""
    tracker.observe(AC, state, device, room, start)
    t = start + HEAD_OFFSET_SETTLE_S
    for _ in range(n):
        tracker.observe(AC, state, device, room, t)
        t += step
    return t


def test_learns_the_offset_per_running_direction():
    tracker = HeadOffsetTracker()
    t = feed(tracker, "heat", 22.5, 21.0)
    feed(tracker, "cool", 25.0, 24.0, start=t)
    assert tracker.offset(AC, "heat") == pytest.approx(1.5)
    assert tracker.offset(AC, "cool") == pytest.approx(1.0)
    assert tracker.offset(AC, "idle") == 0.0
    assert tracker.dirty


def test_idle_feeds_the_idle_offset_and_off_teaches_nothing():
    tracker = HeadOffsetTracker()
    feed(tracker, "off", 26.0, 24.0)
    assert tracker.offset(AC, "idle") == 0.0
    feed(tracker, "idle", 26.0, 24.0, start=10_000.0)
    assert tracker.offset(AC, "idle") == pytest.approx(2.0)


def test_readings_right_after_a_start_are_skipped():
    """The offset builds up with the airflow: the first minutes still carry the idle reading."""
    tracker = HeadOffsetTracker()
    tracker.observe(AC, "heat", 21.0, 21.0, 0.0)
    for t in range(30, int(HEAD_OFFSET_SETTLE_S), 30):
        tracker.observe(AC, "heat", 21.0, 21.0, float(t))
    for i in range(HEAD_OFFSET_MIN_SAMPLES):
        tracker.observe(AC, "heat", 22.5, 21.0, HEAD_OFFSET_SETTLE_S + 30.0 * i)
    assert tracker.get_state()[AC]["heat"][1] == HEAD_OFFSET_MIN_SAMPLES
    assert tracker.offset(AC, "heat") == pytest.approx(1.5)


def test_a_state_change_restarts_the_settle_period():
    tracker = HeadOffsetTracker()
    t = feed(tracker, "heat", 22.5, 21.0, n=3)
    tracker.observe(AC, "idle", 23.0, 21.0, t)
    tracker.observe(AC, "heat", 22.5, 21.0, t + 30.0)
    tracker.observe(AC, "heat", 22.5, 21.0, t + 60.0)  # inside the new settle period
    assert tracker.get_state()[AC]["heat"][1] == 3


def test_offset_stays_zero_until_enough_readings():
    tracker = HeadOffsetTracker()
    feed(tracker, "cool", 25.0, 24.0, n=HEAD_OFFSET_MIN_SAMPLES - 1)
    assert tracker.offset(AC, "cool") == 0.0


@pytest.mark.parametrize("state", ["fan", "off", None])
def test_unknown_states_teach_nothing(state):
    tracker = HeadOffsetTracker()
    feed(tracker, state, 25.0, 24.0)
    assert tracker.get_state() == {}


def test_missing_readings_teach_nothing():
    tracker = HeadOffsetTracker()
    feed(tracker, "cool", None, 24.0)
    feed(tracker, "cool", 25.0, None)
    assert tracker.get_state() == {}


def test_non_finite_readings_and_stored_values_are_ignored():
    """A NaN reading must not poison the EMA (round(NaN) would then break control)."""
    tracker = HeadOffsetTracker()
    t = feed(tracker, "heat", 22.5, 21.0)
    feed(tracker, "heat", float("nan"), 21.0, start=t)
    feed(tracker, "heat", 22.5, float("inf"), start=t + 10_000)
    assert tracker.offset(AC, "heat") == pytest.approx(1.5)
    restored = HeadOffsetTracker()
    restored.load_state({AC: {"heat": [float("nan"), 50], "cool": [1.0, 50]}})
    assert "heat" not in restored.get_state()[AC]
    assert restored.offset(AC, "cool") == 1.0


def test_implausible_offset_is_ignored():
    """Four kelvin and more is a misplaced or broken sensor, not a bias to correct."""
    tracker = HeadOffsetTracker()
    feed(tracker, "heat", 27.0, 21.0)
    assert tracker.get_state() == {}


def test_follows_a_changing_offset():
    tracker = HeadOffsetTracker()
    t = feed(tracker, "cool", 25.0, 24.0)
    feed(tracker, "cool", 26.0, 24.0, start=t, n=100)
    assert tracker.offset(AC, "cool") == pytest.approx(2.0, abs=0.05)


def test_state_round_trips_and_skips_malformed_entries():
    tracker = HeadOffsetTracker()
    t = feed(tracker, "heat", 22.5, 21.0)
    feed(tracker, "idle", 23.0, 21.0, start=t)
    restored = HeadOffsetTracker()
    restored.load_state(
        {
            **tracker.get_state(),
            "climate.broken": {"heat": "x", "cool": [9.0, 50], "vent": [1.0, 50]},
            "climate.junk": 3,
        }
    )
    assert restored.offset(AC, "heat") == pytest.approx(1.5)
    assert restored.offset(AC, "idle") == pytest.approx(2.0)
    assert "climate.broken" not in restored.get_state()
    assert "climate.junk" not in restored.get_state()
    assert not restored.dirty


def test_prune_drops_removed_devices():
    tracker = HeadOffsetTracker()
    tracker.load_state({AC: {"cool": [1.0, 50]}, "climate.gone": {"idle": [2.0, 50]}})
    tracker.prune({AC})
    assert tracker.dirty
    assert set(tracker.get_state()) == {AC}
    tracker.dirty = False
    tracker.prune({AC})
    assert not tracker.dirty


def test_applied_offset_is_on_a_half_degree_grid_with_hysteresis():
    """EMA noise must not move setpoints: a whole-degree device flipped its setback by 1 K on 0.02 K."""
    tracker = HeadOffsetTracker()

    def applied(value):
        tracker._offsets[AC]["idle"][0] = value
        return tracker.offset(AC, "idle")

    tracker.load_state({AC: {"idle": [0.02, 50]}})
    assert tracker.offset(AC, "idle") == 0.0
    # Noise around a grid edge keeps the applied value
    assert [applied(v) for v in (-0.1, 0.13, 0.3, 0.2, -0.3)] == [0.0] * 5
    # A real shift moves it to the nearest grid value, and it stays there on the way back
    assert applied(0.4) == 0.5
    assert applied(0.2) == 0.5
    assert applied(1.06) == 1.0
    assert applied(1.93) == 2.0


def test_partial_heating_calibration_can_break_startup_deadlock():
    tracker = HeadOffsetTracker()
    tracker.load_state({AC: {"heat": [3.363, 5]}})
    assert tracker.offset(AC, "heat") == 2.5
    assert tracker.offset(AC, "cool") == 0.0
    tracker.load_state({AC: {"heat": [3.363, 2]}})
    assert tracker.offset(AC, "heat") == 0.0


def test_thermostat_stall_recovery_is_bounded_transient_and_not_learned():
    tracker = HeadOffsetTracker()
    args = {
        "eligible": True,
        "idle": True,
        "room_temp": 18.1,
        "target": 20.0,
        "head_temp": 23.0,
        "head_setpoint": 21.0,
    }
    tracker.update_heating_recovery(AC, now=0, **args)
    tracker.update_heating_recovery(AC, now=299, **args)
    assert tracker.offset(AC, "heat") == 0.0
    tracker.update_heating_recovery(AC, now=300, **args)
    assert tracker.offset(AC, "heat") == 4.5
    assert tracker.offset(AC, "cool") == 0.0
    assert tracker.get_state() == {}
    tracker.update_heating_recovery(AC, now=330, **{**args, "idle": False})
    assert tracker.offset(AC, "heat") == 4.5
    tracker.update_heating_recovery(AC, now=360, **{**args, "room_temp": 19.6})
    assert tracker.offset(AC, "heat") == 0.0


@pytest.mark.parametrize("change", [{"eligible": False}, {"head_temp": 30}, {"room_temp": None}, {"idle": False}])
def test_recovery_ignores_ineligible_and_unreliable_measurements(change):
    tracker = HeadOffsetTracker()
    args = {
        "eligible": True,
        "idle": True,
        "room_temp": 18.1,
        "target": 20.0,
        "head_temp": 23.0,
        "head_setpoint": 21.0,
        **change,
    }
    tracker.update_heating_recovery(AC, now=0, **args)
    tracker.update_heating_recovery(AC, now=600, **args)
    assert tracker.offset(AC, "heat") == 0.0


def test_studio_stall_recovery_survives_head_warming_and_clears_near_target():
    tracker = HeadOffsetTracker()
    args = {
        "eligible": True,
        "idle": True,
        "room_temp": 19.4,
        "target": 21.0,
        "head_temp": 24.0,
        "head_setpoint": 22.0,
    }
    tracker.update_heating_recovery(AC, now=0, **args)
    tracker.update_heating_recovery(AC, now=300, **args)
    assert tracker.offset(AC, "heat") == 4.5
    tracker.update_heating_recovery(AC, now=330, **{**args, "idle": False, "head_temp": 26.0})
    assert tracker.offset(AC, "heat") == 4.5
    stalled_again = {**args, "room_temp": 19.6, "head_temp": 26.0, "head_setpoint": 26.0}
    tracker.update_heating_recovery(AC, now=360, **stalled_again)
    tracker.update_heating_recovery(AC, now=660, **stalled_again)
    assert tracker.offset(AC, "heat") == 6.0
    assert tracker.get_state() == {}
    tracker.update_heating_recovery(AC, now=690, **{**stalled_again, "room_temp": 20.6})
    assert tracker.offset(AC, "heat") == 0.0


_STALLED = {
    "eligible": True,
    "idle": True,
    "room_temp": 19.4,
    "target": 21.0,
    "head_temp": 24.0,
    "head_setpoint": 22.0,
}
_NEVER_RECOVERED = {"state": "inactive", "offset_k": 0.0, "last_end_reason": None, "last_end_gap_k": None}


def _active_recovery():
    tracker = HeadOffsetTracker()
    tracker.update_heating_recovery(AC, now=0, **_STALLED)
    tracker.update_heating_recovery(AC, now=300, **_STALLED)
    return tracker


def test_recovery_snapshot_reports_confirming_and_active():
    tracker = HeadOffsetTracker()
    assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED
    tracker.update_heating_recovery(AC, now=0, **_STALLED)
    assert tracker.recovery_snapshot(AC) == {**_NEVER_RECOVERED, "state": "confirming"}
    tracker.update_heating_recovery(AC, now=300, **_STALLED)
    assert tracker.recovery_snapshot(AC) == {**_NEVER_RECOVERED, "state": "active", "offset_k": 4.5}
    # A renewed stall keeps the timer running, but the held offset takes precedence.
    tracker.update_heating_recovery(AC, now=330, **{**_STALLED, "idle": False})
    tracker.update_heating_recovery(AC, now=360, **_STALLED)
    assert tracker.recovery_snapshot(AC)["state"] == "active"


@pytest.mark.parametrize(
    ("change", "reason", "gap"),
    [
        ({"eligible": False, "head_temp": None, "head_setpoint": None}, "ineligible", None),
        ({"head_temp": None}, "invalid_reading", None),
        ({"head_setpoint": float("nan")}, "invalid_reading", 4.6),
        ({"room_temp": float("inf")}, "invalid_reading", None),
        ({"room_temp": 20.6}, "near_target", 3.4),
        ({"head_temp": 19.0}, "head_below_room", -0.4),
        ({"room_temp": 19.9, "head_temp": 28.0}, "gap_over_limit", 8.1),
    ],
)
def test_recovery_snapshot_explains_why_an_active_recovery_ended(change, reason, gap):
    tracker = _active_recovery()
    tracker.update_heating_recovery(AC, now=330, **{**_STALLED, **change})
    assert tracker.offset(AC, "heat") == 0.0
    ended = {"state": "inactive", "offset_k": 0.0, "last_end_reason": reason, "last_end_gap_k": gap}
    assert tracker.recovery_snapshot(AC) == ended
    # Later cycles without a recovery must not overwrite what ended the last one.
    tracker.update_heating_recovery(AC, now=360, **{**_STALLED, "eligible": False})
    assert tracker.recovery_snapshot(AC) == ended


def test_an_unconfirmed_stall_has_no_end_reason():
    tracker = HeadOffsetTracker()
    tracker.update_heating_recovery(AC, now=0, **_STALLED)
    tracker.update_heating_recovery(AC, now=30, **{**_STALLED, "eligible": False})
    assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED


def test_recovery_holds_at_the_studio_gap_of_6_6():
    tracker = _active_recovery()
    tracker.update_heating_recovery(AC, now=330, **{**_STALLED, "idle": False, "head_temp": 26.0})
    assert tracker.recovery_snapshot(AC)["state"] == "active"
    assert tracker.offset(AC, "heat") == 4.5


def test_recovery_end_data_is_transient():
    for forget in (lambda t: t.prune(set()), lambda t: t.load_state({})):
        tracker = _active_recovery()
        tracker.update_heating_recovery(AC, now=330, **{**_STALLED, "eligible": False})
        assert tracker.get_state() == {}
        assert not tracker.dirty
        forget(tracker)
        assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED


def test_reading_the_recovery_snapshot_changes_nothing():
    tracker = HeadOffsetTracker()
    for _ in range(3):
        tracker.recovery_snapshot(AC)
    assert not (tracker._recovery or tracker._recovery_since or tracker._recovery_end or tracker.dirty)
