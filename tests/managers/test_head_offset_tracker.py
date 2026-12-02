"""Learned AC sensor offset (device reading - room sensor), ported from upstream #461 (state names instead of hvac_action)."""

from __future__ import annotations

import math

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
    """More than ten kelvin is a misplaced or broken sensor, not a bias to correct."""
    tracker = HeadOffsetTracker()
    feed(tracker, "heat", 31.5, 21.0)
    assert tracker.get_state() == {}


@pytest.mark.parametrize(("device", "expected"), [(23.0, 5.5), (25.0, 7.5), (27.5, 10.0)])
def test_a_wall_unit_reading_far_warmer_while_heating_is_learned(device, expected):
    """A unit under the ceiling read 5 to 8 K above the room while heating. Those readings were
    dropped, so the learned offset stayed near 3.5 K and the unit stopped with the room too cold."""
    tracker = HeadOffsetTracker()
    feed(tracker, "heat", device, 17.5)
    assert tracker.offset(AC, "heat") == pytest.approx(expected)


def test_dropping_large_readings_no_longer_holds_the_offset_down():
    tracker = HeadOffsetTracker()
    tracker.load_state({AC: {"heat": [3.5, 14]}})
    feed(tracker, "heat", 24.5, 17.5, n=120)
    assert tracker.offset(AC, "heat") == pytest.approx(7.0, abs=0.1)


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
            "climate.broken": {"heat": "x", "cool": [10.5, 50], "vent": [1.0, 50]},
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
    tracker.update_heating_recovery(AC, now=599, **args)
    assert tracker.offset(AC, "heat") == 0.0
    tracker.update_heating_recovery(AC, now=600, **args)
    assert tracker.offset(AC, "heat") == 4.5
    assert tracker.offset(AC, "cool") == 0.0
    assert tracker.get_state() == {}
    tracker.update_heating_recovery(AC, now=630, **{**args, "idle": False})
    assert tracker.offset(AC, "heat") == 4.5
    tracker.update_heating_recovery(AC, now=660, **{**args, "room_temp": 19.6})
    assert tracker.offset(AC, "heat") == 0.0


@pytest.mark.parametrize("change", [{"eligible": False}, {"head_temp": 30.2}, {"room_temp": None}, {"idle": False}])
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
    tracker.update_heating_recovery(AC, now=600, **args)
    assert tracker.offset(AC, "heat") == 4.5
    tracker.update_heating_recovery(AC, now=630, **{**args, "idle": False, "head_temp": 26.0})
    assert tracker.offset(AC, "heat") == 4.5
    stalled_again = {**args, "room_temp": 19.6, "head_temp": 26.0, "head_setpoint": 26.0}
    tracker.update_heating_recovery(AC, now=660, **stalled_again)
    tracker.update_heating_recovery(AC, now=1260, **stalled_again)
    assert tracker.offset(AC, "heat") == 6.0
    assert tracker.get_state() == {}
    tracker.update_heating_recovery(AC, now=1290, **{**stalled_again, "room_temp": 20.6})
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
    tracker.update_heating_recovery(AC, now=600, **_STALLED)
    return tracker


def test_recovery_snapshot_reports_confirming_and_active():
    tracker = HeadOffsetTracker()
    assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED
    tracker.update_heating_recovery(AC, now=0, **_STALLED)
    assert tracker.recovery_snapshot(AC) == {**_NEVER_RECOVERED, "state": "confirming"}
    tracker.update_heating_recovery(AC, now=600, **_STALLED)
    assert tracker.recovery_snapshot(AC) == {**_NEVER_RECOVERED, "state": "active", "offset_k": 4.5}
    # A renewed stall keeps the timer running, but the held offset takes precedence.
    tracker.update_heating_recovery(AC, now=630, **{**_STALLED, "idle": False})
    tracker.update_heating_recovery(AC, now=660, **_STALLED)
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
        ({"room_temp": 19.9, "head_temp": 32.0}, "gap_over_limit", 12.1),
    ],
)
def test_recovery_snapshot_explains_why_an_active_recovery_ended(change, reason, gap):
    tracker = _active_recovery()
    tracker.update_heating_recovery(AC, now=630, **{**_STALLED, **change})
    assert tracker.offset(AC, "heat") == 0.0
    ended = {"state": "inactive", "offset_k": 0.0, "last_end_reason": reason, "last_end_gap_k": gap}
    assert tracker.recovery_snapshot(AC) == ended
    # Later cycles without a recovery must not overwrite what ended the last one.
    tracker.update_heating_recovery(AC, now=660, **{**_STALLED, "eligible": False})
    assert tracker.recovery_snapshot(AC) == ended


def test_an_unconfirmed_stall_has_no_end_reason():
    tracker = HeadOffsetTracker()
    tracker.update_heating_recovery(AC, now=0, **_STALLED)
    tracker.update_heating_recovery(AC, now=30, **{**_STALLED, "eligible": False})
    assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED


def test_recovery_holds_at_the_studio_gap_of_6_6():
    tracker = _active_recovery()
    tracker.update_heating_recovery(AC, now=630, **{**_STALLED, "idle": False, "head_temp": 26.0})
    assert tracker.recovery_snapshot(AC)["state"] == "active"
    assert tracker.offset(AC, "heat") == 4.5


def test_recovery_end_data_is_transient():
    for forget in (lambda t: t.prune(set()), lambda t: t.load_state({})):
        tracker = _active_recovery()
        tracker.update_heating_recovery(AC, now=630, **{**_STALLED, "eligible": False})
        assert tracker.get_state() == {}
        assert not tracker.dirty
        forget(tracker)
        assert tracker.recovery_snapshot(AC) == _NEVER_RECOVERED


def test_reading_the_recovery_snapshot_changes_nothing():
    tracker = HeadOffsetTracker()
    for _ in range(3):
        tracker.recovery_snapshot(AC)
    assert not (tracker._recovery or tracker._recovery_since or tracker._recovery_end or tracker.dirty)


class FarStall:
    """An AC whose own sensor reads 8 to 12 K above the room.

    Its setpoint follows the tracker's offset as in production: target plus a
    1.571 K boost plus the offset, rounded down to whole degrees.
    """

    def __init__(self, gap=9.0, learned=2.5, room=18.0):
        self.tracker = HeadOffsetTracker()
        if learned:
            self.tracker.load_state({AC: {"heat": [learned, 20]}})
        self.saved = self.tracker.get_state()
        self.now = 0.0
        self.room = room
        self.head = room + gap
        self.idle = True
        self.eligible = True
        self.reported = 0.0
        self.max_setpoint = 32.0
        self.delivered = True
        self.admitted = True
        self.admissions = 0
        self.setpoint = self.wanted

    @property
    def offset(self):
        return self.tracker.offset(AC, "heat")

    @property
    def wanted(self):
        return min(self.max_setpoint, math.floor(20 + 1.571 + self.offset))

    @property
    def snapshot(self):
        return self.tracker.recovery_snapshot(AC)

    def report(self, room=None):
        self.room = self.room if room is None else room
        self.reported = self.now

    def _admit(self):
        self.admissions += 1
        return self.admitted

    def run(self, seconds, *, report_every=600):
        """Run 30 s cycles. The room sensor repeats its value every *report_every* seconds, or never."""
        for _ in range(int(seconds / 30)):
            self.now += 30
            if report_every and self.now % report_every == 0:
                self.report()
            self.tracker.update_heating_recovery(
                AC,
                eligible=self.eligible,
                idle=self.idle,
                room_temp=self.room,
                target=20.0,
                head_temp=self.head,
                head_setpoint=self.setpoint,
                now=self.now,
                room_age=None if self.reported is None else self.now - self.reported,
                admit=self._admit,
            )
            if self.delivered:
                self.setpoint = self.wanted


@pytest.mark.parametrize("gap", [9.0, 10.0, 11.0, 12.0])
def test_far_stall_rises_in_steps_until_the_setpoint_passes_the_head(gap):
    ac = FarStall(gap)
    assert ac.setpoint == 24  # 24 C against a head at 27 to 30 C: no demand for the AC
    setpoints = [ac.setpoint]
    for _ in range(100):
        ac.run(30)
        if ac.setpoint != setpoints[-1]:
            setpoints.append(ac.setpoint)
        if ac.setpoint > ac.head:
            break
    assert ac.head < ac.setpoint <= ac.head + 1
    assert all(0 < b - a <= 2 for a, b in zip(setpoints, setpoints[1:], strict=False))
    # Nothing more is added once the AC has a demand, even while its power still reads 0 W
    reached = ac.offset
    ac.run(900)
    assert ac.offset == reached
    assert ac.offset <= 10.0


def test_the_far_offset_never_exceeds_10_k():
    ac = FarStall(12.0, room=19.0)  # 10.5 K would be needed to pass a head of 31 C
    ac.run(4000)
    assert ac.offset == 10.0
    assert ac.admissions == 4  # No power is reserved without a step


def test_a_setpoint_above_the_head_is_not_a_stall():
    ac = FarStall(5.0)
    assert ac.setpoint > ac.head
    ac.run(900)
    assert ac.offset == 2.5


def test_a_far_stall_needs_longer_than_one_power_update():
    ac = FarStall()
    ac.run(600)
    assert ac.offset == 2.5
    assert ac.snapshot["state"] == "confirming"
    ac.run(30)
    assert ac.offset == 4.5
    assert ac.snapshot["state"] == "active"
    ac.run(600)
    assert ac.offset == 4.5
    ac.run(30)
    assert ac.offset == 6.5


def test_a_gap_above_12_k_never_starts_a_recovery():
    ac = FarStall(12.1)
    ac.run(3600)
    assert ac.offset == 2.5
    assert ac.snapshot["state"] == "inactive"


def test_a_running_compressor_is_not_a_far_stall():
    ac = FarStall()
    ac.idle = False
    ac.run(3600)
    assert ac.offset == 2.5


def test_far_steps_stop_when_the_setpoint_does_not_follow():
    ac = FarStall(12.0)
    ac.delivered = False
    ac.run(1500)
    assert ac.offset == 4.5
    limited = FarStall(12.0)
    limited.max_setpoint = 26.0
    limited.run(2100)
    assert limited.setpoint == 26
    assert limited.offset == 6.5  # One step found the limit, and no other followed


def test_a_far_step_waits_for_the_power_budget():
    ac = FarStall()
    ac.admitted = False
    ac.run(900)
    assert ac.offset == 2.5
    assert ac.admissions > 1  # Asked again in each cycle
    ac.admitted = True
    ac.run(30)
    assert ac.offset == 4.5


def test_a_normal_recovery_outlasts_one_power_update():
    """A restarted AC can still read 0 W for 5 minutes."""
    near = FarStall(7.0)
    near.run(600)
    assert near.offset == 2.5
    assert near.snapshot["state"] == "confirming"
    near.run(30)
    assert near.offset == 6.0


def test_a_normal_recovery_waits_for_the_power_budget():
    near = FarStall(7.0)
    near.admitted = False
    near.run(900)
    assert near.offset == 2.5
    assert near.admissions > 1
    near.admitted, near.admissions = True, 0
    near.run(900)
    assert near.offset == 6.0
    assert near.admissions == 1  # Nothing is reserved again without a higher offset


def test_a_recovery_below_the_learned_offset_reserves_no_power():
    near = FarStall(2.0)
    near.setpoint, near.delivered = 20, False
    near.run(900)
    assert near.offset == 2.5
    assert near.admissions == 0


def test_a_higher_normal_offset_needs_a_new_confirmation():
    near = FarStall(5.0, learned=0)
    near.run(630)
    assert near.offset == 5.0
    near.head, near.setpoint, near.delivered = 24.0, 24, False
    near.run(600)
    assert near.offset == 5.0
    near.run(30)
    assert near.offset == 6.0


def test_a_far_recovery_without_room_response_is_withdrawn_and_paused():
    ac = FarStall()
    ac.run(1260)
    assert ac.offset == 6.5
    ac.idle = False
    ac.run(1770)
    assert ac.snapshot["state"] == "active"
    ac.run(30)
    assert ac.offset == 2.5
    assert ac.snapshot["last_end_reason"] == "no_room_response"
    assert ac.snapshot["last_end_gap_k"] == 9.0
    ac.idle = True
    for _ in range(119):
        ac.run(30)
        assert ac.offset == 2.5
    ac.run(660)
    assert ac.snapshot["state"] == "active"


def test_a_responding_room_keeps_the_far_recovery():
    """The recorded room rose 0.1 C per 10-minute report while its AC drew about 1 kW."""
    ac = FarStall()
    ac.run(1260)
    ac.idle = False
    for _ in range(6):
        ac.run(600, report_every=None)
        ac.report(round(ac.room + 0.1, 1))
        ac.head = ac.room + 9.0
    ac.run(30, report_every=None)
    assert ac.snapshot["state"] == "active"
    assert ac.offset == 6.5


def test_a_cooling_room_is_no_response():
    ac = FarStall()
    ac.run(1260)
    ac.idle = False
    ac.report(17.9)
    ac.run(1800)
    assert ac.snapshot["last_end_reason"] == "no_room_response"


def test_a_silent_room_sensor_is_not_read_as_no_response():
    ac = FarStall()
    ac.run(1260)
    ac.idle = False
    ac.run(1800, report_every=None)
    assert ac.offset == 2.5
    assert ac.snapshot["last_end_reason"] == "room_sensor_silent"
    # No pause: the stall is confirmed again, and only a new report is missing
    ac.idle = True
    ac.run(1200, report_every=None)
    assert ac.offset == 2.5
    ac.report()
    ac.run(30, report_every=None)
    assert ac.offset == 4.5


def test_one_early_report_is_too_little_to_judge_the_response():
    ac = FarStall()
    ac.run(1260)
    ac.idle = False
    ac.run(300, report_every=None)
    ac.report()
    ac.run(1500, report_every=None)
    assert ac.snapshot["last_end_reason"] == "room_sensor_silent"


@pytest.mark.parametrize("reported", [None, -1801.0])
def test_far_recovery_needs_a_recent_room_report(reported):
    ac = FarStall()
    ac.reported = reported
    ac.run(1500, report_every=None)
    assert ac.offset == 2.5


def test_irregular_room_reports_do_not_delay_the_steps():
    ac = FarStall(9.0)
    for pause in (30, 660, 120, 450):
        ac.run(pause, report_every=None)
        ac.report()
    assert ac.offset == 6.5


def test_the_extra_offset_ends_when_the_gap_is_normal_again():
    ac = FarStall(11.0)
    ac.run(2520)
    assert ac.offset > 6.0
    ac.idle = False
    ac.head = 25.0
    ac.run(30)
    assert ac.offset == 6.0
    assert ac.snapshot["state"] == "active"
    # The room is still supervised
    ac.run(1800)
    assert ac.snapshot["last_end_reason"] == "no_room_response"


def test_a_gap_moving_around_8_k_does_not_restart_the_supervision():
    ac = FarStall()
    ac.run(1260)
    ac.idle = False
    for head in (25.0, 27.0) * 3:
        ac.head = head
        ac.run(300)
    assert ac.snapshot["last_end_reason"] == "no_room_response"


def test_repeating_a_reached_offset_does_not_extend_the_supervision():
    ac = FarStall()
    ac.run(1260)
    assert ac.offset == 6.5
    ac.head = 25.0
    ac.run(30)
    assert ac.offset == 6.0
    ac.head = 27.0
    ac.run(1770)
    assert ac.snapshot["last_end_reason"] == "no_room_response"


def test_an_active_recovery_is_held_and_supervised_above_8_k():
    ac = FarStall(7.0, learned=0)
    ac.run(630)
    held = ac.offset
    assert held == 6.0
    ac.idle = False
    ac.head = 27.0
    ac.run(1800)
    assert ac.offset == held
    ac.run(30)
    assert ac.offset == 0.0
    assert ac.snapshot["last_end_reason"] == "no_room_response"


@pytest.mark.parametrize("change", [{"eligible": False}, {"room": 19.6}, {"head": 31.0}])
def test_a_far_recovery_ends_with_every_normal_end_condition(change):
    ac = FarStall()
    ac.run(1260)
    for name, value in change.items():
        setattr(ac, name, value)
    ac.run(30)
    assert ac.offset == 2.5


def test_a_far_recovery_never_changes_what_was_learned():
    ac = FarStall(11.0)
    for _ in range(100):
        ac.run(30)
        ac.tracker.observe(AC, "idle" if ac.idle else "heat", ac.head, ac.room, ac.now)
        ac.idle = ac.setpoint <= ac.head
    assert ac.snapshot["state"] == "active"
    assert ac.tracker.get_state() == ac.saved
    assert not ac.tracker.dirty


def test_far_recovery_state_is_transient():
    for forget in (lambda t: t.prune(set()), lambda t: t.load_state({})):
        ac = FarStall()
        ac.run(1260)
        ac.idle = False
        ac.run(1800)
        assert ac.tracker._far_paused_until
        ac.tracker._far[AC] = object()
        forget(ac.tracker)
        assert not (ac.tracker._far or ac.tracker._far_paused_until)


def test_an_active_recovery_still_ends_above_8_k_without_a_report_time():
    ac = FarStall(7.0)
    ac.run(630)
    assert ac.snapshot["state"] == "active"
    ac.head, ac.reported = 27.0, None
    ac.run(30, report_every=None)
    assert ac.snapshot["state"] == "inactive"
    assert ac.snapshot["last_end_reason"] == "gap_over_limit"
