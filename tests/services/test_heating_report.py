"""Blocks, pauses and comparisons worked out from the recorded heating data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.roommind.managers.heating_stats import CUT_END, CUT_START, HeatingStats
from custom_components.roommind.services.heating_report import build_report, find_blocks

A, B, C, BOILER = "climate.a", "climate.b", "climate.c", "climate.boiler"
NOW = datetime(2027, 1, 15, 12, tzinfo=UTC)
GROUP = {"id": "g", "name": "Outdoor", "members": [A, B]}


def _ts(days_ago=0, hour=0.0):
    midnight = NOW.replace(hour=0)
    return (midnight - timedelta(days=days_ago) + timedelta(hours=hour)).timestamp()


def _run(eid, days_ago, hour, minutes, flags=0):
    start = _ts(days_ago, hour)
    return [eid, start, start + minutes * 60, flags]


def _day(**extra):
    return {"s": 86400, "o": [10.0 * 86400, 86400], "e": {}, "w": {}, "x": 0, "r": {}, **extra}


def _data(runs=(), days=None, gaps=(), **extra):
    stats = HeatingStats()
    dates = {(NOW - timedelta(days=ago)).date().isoformat(): day for ago, day in (days or {}).items()}
    stats.data.update({"runs": list(runs), "days": dates, "gaps": list(gaps), **extra})
    return stats.data


def _report(data, **kwargs):
    options = {"groups": [GROUP], "acs": [A, B], "boiler": BOILER, "price": 0.0, "now": NOW, "days": 7, **kwargs}
    return build_report(data, **options)


# --- Blocks --------------------------------------------------------------------------------


def test_overlapping_runs_are_one_block():
    [block] = find_blocks([_run(A, 0, 1, 30), _run(B, 0, 1.25, 30)], [A, B])
    assert block["minutes"] == 45
    assert block["overlap_minutes"] == 15
    assert block["units"] == {A, B}


def test_runs_one_after_the_other_are_separate_blocks():
    blocks = find_blocks([_run(B, 0, 2, 15), _run(A, 0, 1, 30)], [A, B])
    assert [block["units"] for block in blocks] == [{A}, {B}]
    assert blocks[1]["pause_minutes"] == 30


def test_a_handover_within_a_minute_stays_one_block():
    [block] = find_blocks([_run(A, 0, 1, 30), _run(B, 0, 1 + 31 / 60, 30)], [A, B])
    assert block["minutes"] == 61
    assert block["overlap_minutes"] == 0


def test_other_devices_do_not_count():
    assert find_blocks([_run(C, 0, 1, 30)], [A, B]) == []


@pytest.mark.parametrize(
    ("first", "second", "gaps"),
    [
        (CUT_END, 0, []),
        (0, CUT_START, []),
        (0, 0, [[_ts(0, 1.6), _ts(0, 1.9)]]),
    ],
)
def test_an_unknown_start_or_end_gives_no_pause(first, second, gaps):
    blocks = find_blocks([_run(A, 0, 1, 30, first), _run(B, 0, 2, 30, second)], [A, B], gaps)
    assert blocks[1]["pause_minutes"] is None
    assert (blocks[0]["minutes"] is None) == bool(first)
    assert (blocks[1]["minutes"] is None) == bool(second)


def test_a_cut_inside_a_block_does_not_hide_its_length():
    """B's end is unknown, but A ran before, during and after it."""
    [block] = find_blocks([_run(A, 0, 1, 60), _run(B, 0, 1.25, 15, CUT_END)], [A, B])
    assert block["minutes"] == 60


# --- Report --------------------------------------------------------------------------------


def test_the_summary_counts_blocks_pauses_and_single_rooms():
    data = _data(
        [_run(A, 1, 1, 15), _run(B, 1, 1.4, 40), _run(A, 1, 1.5, 30), _run(A, 1, 5, 60)],
        {1: _day()},
    )
    now = _report(data)["groups"][0]["current"]
    assert now["blocks"] == 3
    assert now["blocks_per_day"] == 3
    assert now["median_minutes"] == 40
    assert (now["short_blocks"], now["timed_blocks"]) == (1, 3)
    assert (now["short_pauses"], now["pauses"]) == (1, 2)
    assert now["single_share"] == 67
    assert now["run_hours"] == pytest.approx(1.9)
    assert now["overlap_share"] == 26


def test_blocks_per_day_use_the_observed_time():
    data = _data([_run(A, 1, 1, 30), _run(A, 1, 4, 30)], {1: _day(s=43200)})
    assert _report(data)["groups"][0]["current"]["blocks_per_day"] == 4


def test_the_running_block_counts_but_has_no_length_yet():
    data = _data(days={0: _day(s=43200)}, open={A: [NOW.timestamp() - 600, NOW.timestamp(), 0]})
    group = _report(data)["groups"][0]["current"]
    assert (group["blocks"], group["timed_blocks"], group["median_minutes"]) == (1, 0, None)
    assert group["run_hours"] == pytest.approx(0.2)


def test_the_previous_period_has_the_same_length():
    data = _data(
        [_run(A, 1, 1, 30), _run(A, 7, 1, 30), _run(A, 8, 1, 30), _run(A, 14, 1, 30)],
        {ago: _day() for ago in (1, 7, 8, 14)},
    )
    group = _report(data)["groups"][0]
    assert group["current"]["blocks"] == 1
    assert group["previous"]["blocks"] == 2


def test_without_earlier_data_there_is_no_previous_period():
    report = _report(_data([_run(A, 1, 1, 30)], {1: _day()}))
    assert report["groups"][0]["previous"] is None
    assert report["system"]["previous"] is None


def test_energy_per_degree_day_uses_only_complete_days():
    full = {A: [3.0, 86400], B: [2.0, 86400]}
    data = _data(
        days={
            0: _day(e=full),  # today is not over
            1: _day(e=full),
            2: _day(e={A: [3.0, 86400]}),  # one device without readings
            3: _day(e=full, s=40000),  # half a day missing
            4: _day(e={A: [3.0, 86400], B: [2.0, 20000]}),
            5: _day(e=full, o=[10.0 * 20000, 20000]),
        }
    )
    now = _report(data, price=0.25)["groups"][0]["current"]
    assert now["energy_days"] == 1
    assert now["kwh_per_degree_day"] == 0.5  # 5 kWh, 20 - 10 = 10 degree days
    assert now["kwh"] == 28.0  # everything that was measured
    assert now["cost"] == 7.0


def test_warm_days_have_no_degree_days():
    data = _data(days={1: _day(o=[22.0 * 86400, 86400], e={A: [1, 86400], B: [1, 86400]})})
    assert _report(data)["groups"][0]["current"]["kwh_per_degree_day"] is None


def test_without_power_readings_there_is_no_energy():
    now = _report(_data([_run(A, 1, 1, 30)], {1: _day()}), price=0.25)["groups"][0]["current"]
    assert (now["kwh"], now["cost"], now["kwh_per_degree_day"]) == (None, None, None)


def test_system_figures():
    data = _data(
        [_run(BOILER, 1, 6, 30), _run(BOILER, 1, 9, 60)],
        {
            1: _day(x=3, w={"power": 1800, "min_off": 3600}, r={"sala": [86400, 8640, 43200]}),
            2: _day(x=1, r={"sala": [86400, 0, 0]}),
        },
    )
    now = _report(data)["system"]["current"]
    assert (now["boiler_starts"], now["boiler_hours"]) == (2, 1.5)
    assert now["switches"] == 4
    assert now["wait_hours"] == {"power": 0.5, "min_off": 1.0, "start_margin": 0.0, "max_active": 0.0}
    assert now["outdoor"] == 10.0
    assert now["degree_days"] == 20.0
    assert now["rooms"] == {"sala": {"below_share": 5, "shortfall": 0.25}}
    assert now["shortfall"] == 0.25


def test_without_a_boiler_there_are_no_boiler_figures():
    now = _report(_data(days={1: _day()}), boiler="")["system"]["current"]
    assert (now["boiler_starts"], now["boiler_hours"]) == (None, None)


def test_every_day_of_the_period_is_listed_even_without_data():
    data = _data([_run(A, 1, 1, 30)], {1: _day(e={A: [2, 86400], B: [0, 86400]})})
    days = _report(data)["groups"][0]["days"]
    assert len(days) == 7
    assert days[-1]["date"] == "2027-01-15"
    assert days[0]["observed_hours"] == 0
    assert days[0]["blocks"] is None
    assert days[-2]["blocks"] == 1
    assert days[-2]["kwh_per_degree_day"] == 0.2


def test_an_ac_without_a_group_has_its_own():
    report = _report(_data([_run(C, 1, 1, 30)], {1: _day()}), acs=[A, B, C])
    assert [(group["id"], group["members"]) for group in report["groups"]] == [("g", [A, B]), (C, [C])]
    assert report["groups"][1]["current"]["blocks"] == 1


def test_a_group_without_acs_is_left_out():
    report = _report(_data(), groups=[GROUP, {"id": "x", "name": "Valves", "members": ["climate.trv"]}])
    assert [group["id"] for group in report["groups"]] == ["g"]


def test_the_timeline_is_cut_to_its_day():
    data = _data(
        [[A, _ts(1, 23), _ts(0, 1), 0], _run(B, 1, 5, 30), _run(BOILER, 0, 3, 60), _run(C, 0, 4, 30)],
        gaps=[[_ts(0, 6), _ts(0, 7)]],
        open={B: [_ts(0, 11), NOW.timestamp(), 0]},
    )
    timeline = _report(data)["timeline"]
    assert timeline["date"] == "2027-01-15"
    assert (timeline["start"], timeline["end"]) == (_ts(0), _ts(-1))
    assert timeline["runs"] == [
        [A, _ts(0), _ts(0, 1)],
        [BOILER, _ts(0, 3), _ts(0, 4)],
        [B, _ts(0, 11), NOW.timestamp()],
    ]
    assert timeline["gaps"] == [[_ts(0, 6), _ts(0, 7)]]
    yesterday = _report(data, timeline_day="2027-01-14")["timeline"]
    assert yesterday["runs"] == [[B, _ts(1, 5), _ts(1, 5.5)], [A, _ts(1, 23), _ts(0)]]


def test_a_day_with_a_clock_change_has_its_real_length():
    from zoneinfo import ZoneInfo

    now = datetime(2027, 3, 28, 12, tzinfo=ZoneInfo("Europe/Rome"))
    timeline = _report(_data(), now=now)["timeline"]
    assert timeline["end"] - timeline["start"] == 23 * 3600


def test_changes_in_the_period_and_the_start_of_the_data_are_listed():
    changes = [[_ts(20), "g|min_off_minutes", 5, 10], [_ts(1, 8), "g|min_off_minutes", 10, 20]]
    report = _report(_data(days={1: _day(), 30: _day()}, changes=changes))
    assert report["changes"] == [{"ts": _ts(1, 8), "key": "g|min_off_minutes", "old": 10, "new": 20}]
    assert report["since"] == (NOW - timedelta(days=30)).date().isoformat()


def test_an_empty_store_gives_an_empty_report():
    report = _report(_data())
    assert report["since"] is None
    assert report["groups"][0]["current"]["blocks"] == 0
    assert report["groups"][0]["current"]["blocks_per_day"] is None
    assert report["system"]["current"]["shortfall"] is None
