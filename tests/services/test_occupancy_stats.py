"""Pet Comfort Mode in the analytics: time per occupancy and what the room did for the pets."""

from __future__ import annotations

from custom_components.roommind.services.analytics_stats import compute_occupancy_stats
from custom_components.roommind.utils.history_store import DETAIL_FIELDS, HistoryStore


def _point(minute, occupancy, **values):
    return {"ts": minute * 60.0, "occupancy_mode": occupancy, "room_temp": 18.0, "heat_target": 18.0, **values}


def test_time_per_occupancy_and_pet_figures():
    pets = {"target_reason": "pets_only"}
    points = [
        _point(0, "home", mode="heating", ac_power_w=900.0),
        _point(10, "pets_only", mode="heating", ac_power_w=600.0, room_temp=17.0, **pets),
        _point(20, "pets_only", mode="idle", ac_power_w=0.0, room_temp=18.4, **pets),
        _point(30, "away", mode="idle", room_temp=15.0),
        _point(40, "home"),
    ]
    stats = compute_occupancy_stats(points, "auto")
    assert stats["hours"]["pets_only"] == 0.33
    assert (stats["heating_hours"], stats["cooling_hours"], stats["below_hours"]) == (0.17, 0.0, 0.17)
    assert (stats["temp_min"], stats["temp_max"], stats["ac_energy_kwh"]) == (17.0, 18.4, 0.1)


def test_without_a_power_sensor_no_energy_is_claimed():
    assert compute_occupancy_stats([_point(0, "pets_only"), _point(5, "home")], "auto")["ac_energy_kwh"] is None


def test_rows_from_before_the_feature_give_nothing():
    assert compute_occupancy_stats([_point(0, ""), {"ts": 60.0, "room_temp": 18.0}], "auto") is None


def test_an_old_history_file_gets_the_column(tmp_path):
    store = HistoryStore(str(tmp_path))
    old = [name for name in DETAIL_FIELDS if name != "occupancy_mode"]
    row = {"timestamp": "1.0", "room_temp": "20.5"}
    (tmp_path / "sala_detail.csv").write_text(
        ",".join(old) + "\n" + ",".join(row.get(name, "") for name in old) + "\n", encoding="utf-8"
    )
    store.record("sala", {"room_temp": 18.0, "occupancy_mode": "pets_only"}, timestamp=2.0)
    lines = (tmp_path / "sala_detail.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0].split(",") == DETAIL_FIELDS
    column = DETAIL_FIELDS.index("occupancy_mode")
    assert [line.split(",")[column] for line in lines[1:]] == ["", "pets_only"]
