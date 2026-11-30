"""Open-loop replay of anonymised heating episodes recorded in November 2026.

Times are seconds from the start of each excerpt. The recorder keeps only value
changes, so identical sensor reports between them are missing and none were
added. Expected power, the baseline, and the recovery's eligible/idle flags were
not recorded: they are declared annotations. This checks diagnostic stability
and tracker state. It cannot show how the room would have responded to other
commands, or that a diagnosis was accurate.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.managers.energy_manager import EnergyManager, _RateStats
from custom_components.roommind.managers.head_offset_tracker import HeadOffsetTracker

T0 = 1_700_000_000.0
AC = "climate.ac"

# Room A: sensor that moves in 0.2 C steps. The version
# running then changed status 14 times in 39 minutes of this excerpt.
ROOM_A_TEMPS = [
    (21, 18.3),
    (150, 18.5),
    (240, 18.7),
    (339, 18.9),
    (465, 19.1),
    (692, 19.3),
    (939, 19.5),
    (1140, 19.7),
    (1367, 19.5),
    (1569, 19.3),
    (1852, 19.1),
    (2270, 18.9),
    (2583, 19.1),
    (2694, 19.3),
]
ROOM_A_POWER = [(0, 21), (90, 989), (390, 716), (691, 601), (991, 755), (1291, 21), (1592, 0), (2492, 682)]
ROOM_A_END = 2820

# Room B: warmed steadily while its estimated AC power stayed mostly low.
ROOM_B_TEMPS = [
    (40, 19.7),
    (292, 19.8),
    (568, 19.9),
    (804, 20.0),
    (948, 20.1),
    (1057, 20.2),
    (1156, 20.3),
    (1364, 20.4),
]
ROOM_B_POWER = [(0, 190), (335, 226), (935, 738), (1235, 224)]
ROOM_B_END = 1400


def _at(series, elapsed):
    return next((point for point in reversed(series) if point[0] <= elapsed), None)


def _replay(temps, power, end, *, target, expected_w, baseline_rate):
    """Feed recorded changes through 30 s cycles after a declared 12-window baseline."""
    states = {
        AC: SimpleNamespace(state="heat", attributes={}),
        "sensor.power": SimpleNamespace(state="0", attributes={"unit_of_measurement": "W"}),
        "sensor.room": SimpleNamespace(state="unknown", attributes={"unit_of_measurement": "°C"}, last_reported=None),
    }
    hass = MagicMock()
    hass.states.get.side_effect = states.get
    manager = EnergyManager(hass)
    manager.predict_power = MagicMock(return_value=(expected_w, 24))
    room = {
        "temperature_sensor": "sensor.room",
        "devices": [{"entity_id": AC, "type": "ac", "power_sensor_entity_id": "sensor.power"}],
    }
    results = []
    for elapsed in range(0, end, 30):
        states["sensor.power"].state = str(_at(power, elapsed)[1])
        if (report := _at(temps, elapsed)) is not None:
            states["sensor.room"].state = str(report[1])
            states["sensor.room"].last_reported = datetime.fromtimestamp(T0 + report[0], UTC)
        result = manager.update_room("room", room, {"target_temp": target, "mode": "heating"}, None, now=T0 + elapsed)
        if elapsed == 0:
            manager._rooms["room"].rate_models["heating"] = _RateStats(12, baseline_rate, 0.0)
        results.append(result)
    return results


def test_room_a_status_is_stable_despite_0_2_degree_steps():
    # 300 W expected is low on purpose, so the cooling window also counts as comparable.
    results = _replay(ROOM_A_TEMPS, ROOM_A_POWER, ROOM_A_END, target=20.0, expected_w=300.0, baseline_rate=4.0)
    statuses = [result["ac_efficiency_status"] for result in results]
    assert sum(a != b for a, b in zip(statuses, statuses[1:], strict=False)) <= 2
    assert "sufficient" in {result["ac_efficiency_evidence"] for result in results}
    rates = list(dict.fromkeys(r["ac_thermal_rate_c_per_h"] for r in results))
    assert rates == [None, pytest.approx(4.71, abs=0.01), pytest.approx(-1.58, abs=0.01)]


def test_room_b_low_power_heating_is_not_an_issue():
    results = _replay(ROOM_B_TEMPS, ROOM_B_POWER, ROOM_B_END, target=21.0, expected_w=350.0, baseline_rate=4.0)
    assert {result["ac_efficiency_status"] for result in results} == {"normal"}
    # The first complete window; the whole 22-minute excerpt averages 1.90 C/h.
    assert results[-1]["ac_thermal_rate_c_per_h"] == pytest.approx(1.59, abs=0.01)


def test_room_b_earlier_recovery_survives_the_gap_that_ended_it_in_1_14_4():
    """Head, room and setpoint were recorded. The eligible and idle flags are annotations.

    The recorded stall lasted 303 s, which confirmed a recovery at the time. It now
    needs 600 s, so the stall is extended, and the later reading is moved with it.
    """
    tracker = HeadOffsetTracker()
    for now, room, head, setpoint, idle in (
        (0, 19.2, 24.0, 22.0, True),
        (187, 19.4, 24.0, 22.0, True),
        (303, 19.4, 24.0, 22.0, True),
    ):
        tracker.update_heating_recovery(
            AC, eligible=True, idle=idle, room_temp=room, target=21.0, head_temp=head, head_setpoint=setpoint, now=now
        )
    assert tracker.recovery_snapshot(AC)["state"] == "confirming"
    tracker.update_heating_recovery(
        AC, eligible=True, idle=True, room_temp=19.4, target=21.0, head_temp=24.0, head_setpoint=22.0, now=600
    )
    assert tracker.recovery_snapshot(AC)["state"] == "active"
    tracker.update_heating_recovery(
        AC, eligible=True, idle=False, room_temp=19.4, target=21.0, head_temp=26.0, head_setpoint=26.0, now=902
    )
    snapshot = tracker.recovery_snapshot(AC)
    assert (snapshot["state"], snapshot["offset_k"], snapshot["last_end_reason"]) == ("active", 4.5, None)


def test_room_c_far_stall_takes_one_step_before_the_recording_ends():
    """Room C started with a warm head. Home Assistant restarted 646 s later.

    Head, room and setpoint were recorded. The power sensor kept publishing 0 W.
    The eligible and idle flags, the report age and the learned offset are
    annotations. The setpoint stays as recorded, so the AC's reaction to the
    step is unknown. After the recording, the head fell to 25 C and the power
    reading later rose to 1140 W without any recovery. This sequence therefore
    does not show that a recovery was needed.
    """
    tracker = HeadOffsetTracker()
    tracker.load_state({AC: {"heat": [2.5, 20]}})
    for now in range(0, 646, 30):
        tracker.update_heating_recovery(
            AC,
            eligible=True,
            idle=True,
            room_temp=18.0,
            target=20.0,
            head_temp=29.0 if now < 219 else 27.0,
            head_setpoint=24.0,
            now=now,
            room_age=now % 600,
        )
        assert tracker.offset(AC, "heat") == (2.5 if now < 600 else 4.5)
    assert tracker.recovery_snapshot(AC)["state"] == "active"
