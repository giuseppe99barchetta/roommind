"""Recording what the heating does: runs, gaps, daily sums, changed settings."""

from __future__ import annotations

import json

import pytest

from custom_components.roommind.managers.heating_stats import (
    CUT_END,
    CUT_START,
    KEEP_DAYS,
    HeatingStats,
    RoomSample,
)

A, B = "climate.a", "climate.b"
T0 = 1_800_000_000.0
DAY = "2027-01-15"


class Recorder:
    """Feeds one sample every 30 seconds."""

    def __init__(self, stats=None, at=T0):
        self.stats = stats or HeatingStats()
        self.now = at
        self.sample = {"units": {A: False}, "outdoor": 5.0}

    def run(self, seconds, *, day=DAY, **changes):
        self.sample.update(changes)
        end = self.now + seconds
        while self.now < end:
            self.stats.update(self.now, day, **self.sample)
            self.now += 30
        return self.stats

    @property
    def runs(self):
        return self.stats.data["runs"]


def test_a_run_is_recorded_with_its_start_and_end():
    rec = Recorder()
    rec.run(300)
    start = rec.now
    rec.run(900, units={A: True})
    end = rec.now
    rec.run(30, units={A: False})
    assert rec.runs == [[A, start, end, 0]]
    assert rec.stats.data["open"] == {}


def test_a_device_found_on_has_an_unknown_start():
    rec = Recorder()
    rec.run(600, units={A: True})
    rec.run(30, units={A: False})
    assert rec.runs[0][3] == CUT_START


def test_a_restart_does_not_split_a_run():
    rec = Recorder()
    rec.run(60)
    start = rec.now
    rec.run(600, units={A: True})
    restarted = HeatingStats()
    restarted.load(json.loads(json.dumps(rec.stats.to_dict())))
    after = Recorder(restarted, at=rec.now + 120)
    after.run(90, units={A: None})  # not available yet
    after.run(300, units={A: True})
    end = after.now
    after.run(30, units={A: False})
    assert after.runs == [[A, start, end, 0]]
    assert restarted.data["gaps"] == []


def test_a_long_outage_cuts_the_run_and_is_remembered():
    rec = Recorder()
    rec.run(60)
    start = rec.now
    rec.run(600, units={A: True})
    last = rec.now - 30
    rec.now += 3600
    back = rec.now
    rec.run(300)
    rec.run(30, units={A: False})
    assert rec.runs[0] == [A, start, last, CUT_END]
    assert rec.runs[1][1] == back and rec.runs[1][3] == CUT_START
    assert rec.stats.data["gaps"] == [[last, back]]
    assert rec.stats.data["days"][DAY]["s"] < 1200  # the outage is not observed time


def test_a_device_unavailable_for_long_ends_its_run_where_it_was_last_seen():
    rec = Recorder()
    rec.run(60)
    rec.run(600, units={A: True})
    last = rec.now - 30
    rec.run(900, units={A: None})
    assert rec.runs == [[A, T0 + 60, last, CUT_END]]
    rec.run(60, units={A: True})
    rec.run(30, units={A: False})
    assert rec.runs[1][3] == CUT_START


def test_a_removed_device_does_not_stay_open():
    rec = Recorder()
    rec.run(60)
    rec.run(600, units={A: True})
    rec.run(30, units={})
    assert rec.runs[0][3] == CUT_END
    assert rec.stats.data["open"] == {}


def test_a_clock_set_back_adds_no_time():
    rec = Recorder()
    rec.run(600)
    before = rec.stats.data["days"][DAY]["s"]
    rec.now -= 7200
    rec.stats.update(rec.now, DAY, **rec.sample)
    assert rec.stats.data["days"][DAY]["s"] == before
    assert rec.stats.data["gaps"] == []


def test_daily_sums_of_time_outdoor_energy_and_waits():
    rec = Recorder()
    rec.run(
        3630,
        outdoor=4.0,
        power={A: 1000.0, B: None},
        waits={"power": 2, "min_off": 0, "start_margin": 1},
    )
    day = rec.stats.data["days"][DAY]
    assert day["s"] == 3600
    assert day["o"] == [pytest.approx(14400), 3600]
    assert day["e"] == {A: [pytest.approx(1.0), 3600]}
    assert day["w"] == {"power": 7200, "start_margin": 3600}


def test_a_missing_outdoor_reading_is_not_zero_degrees():
    rec = Recorder()
    rec.run(630, outdoor=None)
    assert rec.stats.data["days"][DAY]["o"] == [0, 0]


def test_comfort_adds_up_only_what_is_missing():
    rec = Recorder()
    rec.run(3630, rooms={"warm": RoomSample(21.0, 20.0), "cool": RoomSample(19.0, 20.0), "near": RoomSample(19.6, 20)})
    rooms = rec.stats.data["days"][DAY]["r"]
    assert rooms["warm"] == [3600, 0, 0]
    assert rooms["cool"] == [3600, 3600, pytest.approx(3600)]
    assert rooms["near"] == [3600, 0, pytest.approx(1440)]


def test_source_changes_are_counted_across_breaks_and_names():
    rec = Recorder()
    rec.run(60, sources={"a": "secondary"})
    rec.run(60, sources={"a": None})
    rec.run(60, sources={"a": "heat_pump"})  # the native name of the AC
    assert rec.stats.data["days"][DAY]["x"] == 0
    rec.run(60, sources={"a": "both"})
    rec.run(60, sources={"a": "primary"})
    rec.run(60, sources={"a": "secondary"})
    assert rec.stats.data["days"][DAY]["x"] == 2


def test_changed_settings_are_logged_but_not_the_first_or_new_ones():
    rec = Recorder()
    rec.run(60, settings={"g|min_off_minutes": 5})
    assert rec.stats.data["changes"] == []
    rec.run(60, settings={"g|min_off_minutes": 20, "new|min_off_minutes": 5})
    [[_, key, old, new]] = rec.stats.data["changes"]
    assert (key, old, new) == ("g|min_off_minutes", 5, 20)


def test_old_data_is_dropped():
    rec = Recorder()
    rec.run(60)
    rec.run(300, units={A: True})
    rec.run(60, units={A: False})
    rec.now += 3600
    rec.run(60)
    assert rec.runs and rec.stats.data["gaps"]
    rec.now += (KEEP_DAYS + 2) * 86400
    rec.run(60, day="2027-09-01")
    assert rec.runs == []
    assert list(rec.stats.data["days"]) == ["2027-09-01"]
    assert len(rec.stats.data["gaps"]) == 1  # the outage that just ended


@pytest.mark.parametrize("stored", [None, {}, {"runs": 5}, {"runs": [], "days": []}, "broken"])
def test_unusable_stored_data_starts_empty(stored):
    stats = HeatingStats()
    stats.load(stored)
    Recorder(stats).run(90)
    assert stats.data["days"][DAY]["s"] == 60


def test_saved_data_is_a_copy():
    rec = Recorder()
    rec.run(60)
    saved = rec.stats.to_dict()
    rec.run(60)
    assert saved["days"][DAY]["s"] != rec.stats.data["days"][DAY]["s"]


# --- Outdoor sensor that reacts to the AC --------------------------------------------------


def _start(rec, before, at, after, *, on=930):
    """All ACs off, then one start; outdoor moves in straight lines between the three values."""
    steps = 720 // 30
    for i in range(steps):
        rec.run(30, units={A: False}, outdoor=before + (at - before) * i / steps)
    for i in range(on // 30):
        rec.run(30, units={A: True}, outdoor=at + (after - at) * min(1, i / steps))
    rec.run(30, units={A: False})


# Outdoor 12 minutes before, at and 12 minutes after seven recorded AC starts
RECORDED = [
    (5.2, 5.3, 6.9),
    (6.6, 6.1, 5.6),
    (7.0, 6.6, 3.9),
    (5.6, 5.4, 2.1),
    (1.8, 3.7, 1.8),
    (1.8, 2.6, 4.0),
    (4.0, 3.8, 0.7),
]


def test_a_sensor_near_the_outdoor_unit_is_suspected():
    rec = Recorder()
    for values in RECORDED:
        _start(rec, *values)
    assert [bool(flag) for _, flag in rec.stats.data["checks"]] == [False, False, True, True, True, False, True]
    assert rec.stats.outdoor_suspect


@pytest.mark.parametrize(
    "values",
    [
        (8.0, 7.5, 7.0),  # a normal evening
        (10.0, 8.7, 7.4),  # it was falling just as fast before
        (5.0, 5.0, 5.0),
    ],
)
def test_normal_weather_is_not_suspected(values):
    rec = Recorder()
    for _ in range(8):
        _start(rec, *values)
    assert len(rec.stats.data["checks"]) == 8
    assert not rec.stats.outdoor_suspect


def test_the_suspicion_ends_after_normal_starts():
    rec = Recorder()
    for _ in range(8):
        _start(rec, 6.0, 6.0, 3.0)
    assert rec.stats.outdoor_suspect
    for _ in range(5):
        _start(rec, 6.0, 6.0, 6.0)
    assert not rec.stats.outdoor_suspect


def test_another_outdoor_sensor_starts_over():
    rec = Recorder()
    rec.run(60, settings={"outdoor_temp_sensor": "sensor.a"})
    for _ in range(8):
        _start(rec, 6.0, 6.0, 3.0)
    rec.run(60, settings={"outdoor_temp_sensor": "sensor.b"})
    assert rec.stats.data["checks"] == []


@pytest.mark.parametrize("case", ["short", "no_history", "no_reading"])
def test_starts_that_cannot_be_judged_are_skipped(case):
    rec = Recorder()
    if case == "short":
        _start(rec, 6.0, 6.0, 3.0, on=300)
    elif case == "no_history":
        rec.run(60, units={A: False}, outdoor=6.0)
        rec.run(930, units={A: True}, outdoor=3.0)
    else:
        rec.run(780, units={A: False}, outdoor=6.0)
        rec.run(930, units={A: True}, outdoor=None)
    assert rec.stats.data["checks"] == []


def test_the_boiler_does_not_start_an_outdoor_check():
    rec = Recorder()
    rec.sample["not_outdoor"] = {B}
    rec.run(780, units={A: False, B: False}, outdoor=6.0)
    rec.run(930, units={A: False, B: True}, outdoor=3.0)
    assert rec.stats.data["checks"] == []
