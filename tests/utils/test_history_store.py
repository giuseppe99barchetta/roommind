"""Tests for the CSV-based history store."""

from __future__ import annotations

import csv
import os
import time

import pytest

from custom_components.roommind.utils.history_store import DETAIL_FIELDS, HistoryStore


@pytest.fixture
def history_dir(tmp_path):
    return str(tmp_path / "history")


def test_write_and_read(history_dir):
    """Write one record and read it back."""
    store = HistoryStore(history_dir)
    store.record(
        "living_room",
        {
            "room_temp": 21.0,
            "outdoor_temp": 5.0,
            "target_temp": 21.0,
            "mode": "idle",
            "predicted_temp": 21.1,
        },
    )
    rows = store.read_detail("living_room")
    assert len(rows) == 1
    assert rows[0]["room_temp"] == "21.0"


def test_multiple_rooms(history_dir):
    """Each room has separate CSV files."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "heating", "predicted_temp": 20.5},
    )
    store.record(
        "room_b",
        {"room_temp": 25.0, "outdoor_temp": 30.0, "target_temp": 23.0, "mode": "cooling", "predicted_temp": 24.0},
    )
    assert len(store.read_detail("room_a")) == 1
    assert len(store.read_detail("room_b")) == 1


def test_creates_directory(history_dir):
    """Directory is created on first write."""
    store = HistoryStore(history_dir)
    store.record(
        "test_room",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
    )
    assert os.path.isdir(history_dir)


def test_read_empty_room(history_dir):
    """Reading nonexistent room returns empty list."""
    store = HistoryStore(history_dir)
    rows = store.read_detail("nonexistent")
    assert rows == []


def test_remove_room(history_dir):
    """remove_room deletes all files for that room."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a", {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0}
    )
    store.remove_room("room_a")
    assert store.read_detail("room_a") == []


def test_multiple_records(history_dir):
    """Multiple records are stored and read back."""
    store = HistoryStore(history_dir)
    base = time.time()
    for i in range(10):
        store.record(
            "room_a",
            {
                "room_temp": 20.0 + i * 0.1,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "heating",
                "predicted_temp": 20.0 + i * 0.1,
            },
            timestamp=base + i * 60,
        )
    detail_rows = store.read_detail("room_a")
    assert len(detail_rows) == 10


def test_window_open_in_csv(history_dir):
    """window_open field is written and read correctly."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {
            "room_temp": 20.0,
            "outdoor_temp": 5.0,
            "target_temp": 21.0,
            "mode": "idle",
            "predicted_temp": 20.0,
            "window_open": True,
        },
    )
    store.record(
        "room_a",
        {
            "room_temp": 20.0,
            "outdoor_temp": 5.0,
            "target_temp": 21.0,
            "mode": "idle",
            "predicted_temp": 20.0,
            "window_open": False,
        },
    )
    rows = store.read_detail("room_a")
    assert len(rows) == 2
    assert rows[0]["window_open"] == "True"
    assert rows[1]["window_open"] == "False"


def test_read_restores_per_device_power_maps(history_dir):
    """Per-device maps survive the CSV round-trip used at restart."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {
            "ac_device_power_w": {"climate.ac": 420.0},
            "predicted_device_power_w": {"climate.ac": 390.0},
        },
    )

    row = store.read_detail("room_a")[0]

    assert row["ac_device_power_w"] == {"climate.ac": 420.0}
    assert row["predicted_device_power_w"] == {"climate.ac": 390.0}


def test_downsample_preserves_window_open(history_dir):
    """_downsample takes first window_open value from each bucket."""
    store = HistoryStore(history_dir)
    rows = [
        {
            "timestamp": "1000",
            "room_temp": "20.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "20.0",
            "window_open": "True",
        },
        {
            "timestamp": "1060",
            "room_temp": "20.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "20.0",
            "window_open": "True",
        },
        {
            "timestamp": "1500",
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "heating",
            "predicted_temp": "21.0",
            "window_open": "False",
        },
    ]
    result = store._downsample(rows, bucket_seconds=300)
    # Two buckets: 0-300s (ts 1000, 1060) and 300-600s (ts 1500)
    assert len(result) == 2
    assert result[0]["window_open"] == "True"
    assert result[1]["window_open"] == "False"


def test_rotate_moves_old_to_history(history_dir):
    """Rotation moves old detail rows to history file."""
    store = HistoryStore(history_dir)
    now = time.time()
    # Write rows that are "old" (> 48h ago)
    old_ts = now - 50 * 3600  # 50 hours ago
    for i in range(5):
        store.record(
            "room_a",
            {
                "room_temp": 20.0 + i * 0.1,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "heating",
                "predicted_temp": 20.0,
            },
            timestamp=old_ts + i * 60,
        )
    # Write some recent rows
    for i in range(3):
        store.record(
            "room_a",
            {
                "room_temp": 21.0,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "idle",
                "predicted_temp": 21.0,
            },
            timestamp=now + i * 60,
        )

    store.rotate("room_a")

    detail = store.read_detail("room_a")
    history = store.read_history("room_a")
    assert len(detail) == 3  # only recent rows remain
    assert len(history) >= 1  # old rows downsampled to history


# ---------------------------------------------------------------------------
# Timestamp-based filtering
# ---------------------------------------------------------------------------


def test_read_detail_with_start_ts(history_dir):
    """start_ts filters out rows before the given timestamp."""
    store = HistoryStore(history_dir)
    for i in range(5):
        store.record(
            "room_a",
            {
                "room_temp": 20.0,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "idle",
                "predicted_temp": 20.0,
            },
            timestamp=1000.0 + i * 100,
        )

    rows = store.read_detail("room_a", start_ts=1200.0)
    assert len(rows) == 3  # ts 1200, 1300, 1400


def test_read_detail_with_end_ts(history_dir):
    """end_ts filters out rows after the given timestamp."""
    store = HistoryStore(history_dir)
    for i in range(5):
        store.record(
            "room_a",
            {
                "room_temp": 20.0,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "idle",
                "predicted_temp": 20.0,
            },
            timestamp=1000.0 + i * 100,
        )

    rows = store.read_detail("room_a", end_ts=1200.0)
    assert len(rows) == 3  # ts 1000, 1100, 1200


def test_read_detail_with_start_and_end_ts(history_dir):
    """Both start_ts and end_ts filter rows to a range."""
    store = HistoryStore(history_dir)
    for i in range(5):
        store.record(
            "room_a",
            {
                "room_temp": 20.0,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "idle",
                "predicted_temp": 20.0,
            },
            timestamp=1000.0 + i * 100,
        )

    rows = store.read_detail("room_a", start_ts=1100.0, end_ts=1300.0)
    assert len(rows) == 3  # ts 1100, 1200, 1300


def test_read_detail_start_ts_overrides_max_age(history_dir):
    """start_ts takes precedence over max_age."""
    store = HistoryStore(history_dir)
    # Write rows: 2 old, 3 recent
    for i in range(5):
        store.record(
            "room_a",
            {
                "room_temp": 20.0,
                "outdoor_temp": 5.0,
                "target_temp": 21.0,
                "mode": "idle",
                "predicted_temp": 20.0,
            },
            timestamp=1000.0 + i * 100,
        )

    # start_ts=1200 should override max_age and return rows from 1200+
    rows = store.read_detail("room_a", start_ts=1200.0, max_age=99999999)
    assert len(rows) == 3


# ---------------------------------------------------------------------------
# Corrupt timestamp handling
# ---------------------------------------------------------------------------


def test_read_detail_skips_corrupt_timestamps(history_dir):
    """Rows with non-numeric timestamps are silently skipped."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
        timestamp=1000.0,
    )

    # Manually write a corrupt row
    path = store._detail_path("room_a")
    with open(path, "a") as f:
        f.write("bad_ts,20.0,5.0,21.0,idle,20.0,,,,,\n")

    store.record(
        "room_a",
        {"room_temp": 21.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 21.0},
        timestamp=2000.0,
    )

    # With filtering (max_age triggers timestamp parsing)
    rows = store.read_detail("room_a", start_ts=500.0)
    # Should have 2 valid rows, corrupt one skipped
    assert len(rows) == 2


def test_rotate_skips_corrupt_timestamps(history_dir):
    """Rotate silently skips rows with corrupt timestamps."""
    store = HistoryStore(history_dir)
    now = time.time()
    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
        timestamp=now,
    )

    # Write a corrupt row
    path = store._detail_path("room_a")
    with open(path, "a") as f:
        f.write("not_a_number,20.0,5.0,21.0,idle,20.0,,,,,\n")

    # Should not raise
    store.rotate("room_a")
    rows = store.read_detail("room_a")
    assert len(rows) == 1  # only the valid row survives
    assert rows[0]["room_temp"] == "20.0"


# ---------------------------------------------------------------------------
# Downsample edge cases
# ---------------------------------------------------------------------------


def test_downsample_empty(history_dir):
    """Empty input returns empty output."""
    store = HistoryStore(history_dir)
    assert store._downsample([], bucket_seconds=300) == []


def test_downsample_non_numeric_values(history_dir):
    """Non-numeric field values produce empty string in output."""
    store = HistoryStore(history_dir)
    rows = [
        {
            "timestamp": "1000",
            "room_temp": "abc",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "20.0",
            "window_open": "",
            "heating_power": "",
            "solar_irradiance": "",
        },
    ]
    result = store._downsample(rows, bucket_seconds=300)
    assert len(result) == 1
    assert result[0]["room_temp"] == ""  # non-numeric → empty
    assert result[0]["outdoor_temp"] == 5.0


# ---------------------------------------------------------------------------
# _safe_ts edge cases
# ---------------------------------------------------------------------------


def test_safe_ts_valid():
    """Valid timestamp returns float."""
    assert HistoryStore._safe_ts({"timestamp": "1234.5"}) == 1234.5


def test_safe_ts_missing_key():
    """Missing timestamp key returns 0.0."""
    assert HistoryStore._safe_ts({}) == 0.0


def test_safe_ts_non_numeric():
    """Non-numeric timestamp returns 0.0."""
    assert HistoryStore._safe_ts({"timestamp": "abc"}) == 0.0


def test_safe_ts_none_value():
    """None timestamp returns 0.0."""
    assert HistoryStore._safe_ts({"timestamp": None}) == 0.0


def test_rotate_trims_old_history(history_dir):
    """rotate() should trim history records older than HISTORY_MAX_AGE."""
    import time as _time

    from custom_components.roommind.utils.history_store import HISTORY_MAX_AGE

    store = HistoryStore(history_dir)
    # Write one very old record directly into history
    old_ts = _time.time() - HISTORY_MAX_AGE - 1000
    store._append_history("room1", [{"timestamp": str(old_ts), "room_temp": "20.0"}])
    assert len(store.read_history("room1")) == 1
    store.rotate("room1")
    assert len(store.read_history("room1")) == 0


# ---------------------------------------------------------------------------
# device_setpoint field
# ---------------------------------------------------------------------------


def test_device_setpoint_in_csv(history_dir):
    """device_setpoint is written to CSV and read back correctly."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {
            "room_temp": 20.0,
            "outdoor_temp": 5.0,
            "target_temp": 21.0,
            "mode": "heating",
            "predicted_temp": 20.5,
            "device_setpoint": 24.5,
        },
    )
    rows = store.read_detail("room_a")
    assert len(rows) == 1
    assert rows[0]["device_setpoint"] == "24.5"


def test_device_setpoint_missing_defaults_empty(history_dir):
    """Missing device_setpoint defaults to empty string in CSV."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {
            "room_temp": 20.0,
            "outdoor_temp": 5.0,
            "target_temp": 21.0,
            "mode": "idle",
            "predicted_temp": 20.0,
        },
    )
    rows = store.read_detail("room_a")
    assert len(rows) == 1
    assert rows[0]["device_setpoint"] == ""


def test_migrate_header_rewrites_old_format(history_dir):
    """CSV with outdated header is rewritten with current DETAIL_FIELDS."""
    from custom_components.roommind.utils.history_store import DETAIL_FIELDS

    store = HistoryStore(history_dir)
    os.makedirs(history_dir, exist_ok=True)
    path = store._detail_path("room_a")

    old_fields = ["timestamp", "room_temp", "outdoor_temp", "target_temp", "mode"]
    import csv

    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=old_fields)
        writer.writeheader()
        writer.writerow(
            {"timestamp": "1000", "room_temp": "20.0", "outdoor_temp": "5.0", "target_temp": "21.0", "mode": "heating"}
        )

    store.record(
        "room_a",
        {"room_temp": 22.0, "outdoor_temp": 6.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 21.5},
        timestamp=2000.0,
    )

    rows = store.read_detail("room_a")
    assert len(rows) == 2
    assert rows[0]["room_temp"] == "20.0"
    assert rows[0].get("predicted_temp") == ""
    assert rows[1]["room_temp"] == "22.0"

    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == DETAIL_FIELDS


def test_migrate_header_noop_when_current(history_dir):
    """CSV with current header is not rewritten."""
    store = HistoryStore(history_dir)
    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
        timestamp=1000.0,
    )
    store.record(
        "room_a",
        {"room_temp": 21.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 21.0},
        timestamp=2000.0,
    )
    rows = store.read_detail("room_a")
    assert len(rows) == 2


def test_migrate_header_handles_corrupt_file(history_dir):
    """Migration silently handles corrupt CSV files."""
    store = HistoryStore(history_dir)
    os.makedirs(history_dir, exist_ok=True)
    path = store._detail_path("room_a")

    with open(path, "w") as f:
        f.write("\x00\x00\x00invalid csv content\n")

    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
        timestamp=1000.0,
    )
    rows = store.read_detail("room_a")
    assert len(rows) >= 1


def test_read_detail_with_max_age(history_dir):
    """max_age filters out rows older than the specified seconds."""
    store = HistoryStore(history_dir)
    now = time.time()
    store.record(
        "room_a",
        {"room_temp": 20.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 20.0},
        timestamp=now - 7200,
    )
    store.record(
        "room_a",
        {"room_temp": 21.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 21.0},
        timestamp=now - 1800,
    )
    store.record(
        "room_a",
        {"room_temp": 22.0, "outdoor_temp": 5.0, "target_temp": 21.0, "mode": "idle", "predicted_temp": 22.0},
        timestamp=now - 60,
    )

    rows = store.read_detail("room_a", max_age=3600)
    assert len(rows) == 2
    assert rows[0]["room_temp"] == "21.0"
    assert rows[1]["room_temp"] == "22.0"


def test_downsample_takes_first_device_setpoint(history_dir):
    """_downsample takes first device_setpoint value from each bucket (not averaged)."""
    store = HistoryStore(history_dir)
    rows = [
        {
            "timestamp": "1000",
            "room_temp": "20.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "heating",
            "predicted_temp": "20.0",
            "window_open": "",
            "heating_power": "80",
            "solar_irradiance": "",
            "blind_position": "",
            "device_setpoint": "24.0",
        },
        {
            "timestamp": "1060",
            "room_temp": "20.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "heating",
            "predicted_temp": "20.0",
            "window_open": "",
            "heating_power": "80",
            "solar_irradiance": "",
            "blind_position": "",
            "device_setpoint": "26.0",
        },
    ]
    result = store._downsample(rows, bucket_seconds=300)
    assert len(result) == 1
    assert result[0]["device_setpoint"] == "24.0"


def _write_old_format(path, rows):
    import csv

    old_fields = ["timestamp", "room_temp", "mode"]
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=old_fields)
        writer.writeheader()
        writer.writerows(rows)


def test_rewrite_failure_leaves_original_file_intact(history_dir, monkeypatch):
    """A crash while rewriting a CSV must not truncate the existing file (S1)."""
    import csv

    store = HistoryStore(history_dir)
    for ts in (1000.0, 2000.0):
        store.record("room_a", {"room_temp": 20.0, "mode": "idle"}, timestamp=ts)
    path = store._detail_path("room_a")
    with open(path, "rb") as f:
        before = f.read()

    def boom(self, rows):
        raise OSError("disk full")

    monkeypatch.setattr(csv.DictWriter, "writerows", boom)
    with pytest.raises(OSError):
        store._rewrite_csv(path, [{"timestamp": 3000.0}])

    with open(path, "rb") as f:
        assert f.read() == before
    assert os.listdir(history_dir) == ["room_a_detail.csv"]


def test_failed_header_migration_does_not_append(history_dir, monkeypatch, caplog):
    """If the old file cannot be migrated, record() must not mix formats (S1, review R7)."""
    import csv

    store = HistoryStore(history_dir)
    os.makedirs(history_dir, exist_ok=True)
    path = store._detail_path("room_a")
    _write_old_format(path, [{"timestamp": "1000", "room_temp": "20.0", "mode": "heating"}])
    with open(path, "rb") as f:
        before = f.read()

    def boom(self, rows):
        raise OSError("disk full")

    monkeypatch.setattr(csv.DictWriter, "writerows", boom)
    store.record("room_a", {"room_temp": 22.0, "mode": "idle"}, timestamp=2000.0)

    with open(path, "rb") as f:
        assert f.read() == before
    assert "room_a_detail.csv" in caplog.text


def test_read_filters_out_of_order_timestamps(history_dir):
    """Filtering scans the whole file: rows are not guaranteed to be sorted (P1, review R6)."""
    store = HistoryStore(history_dir)
    for ts in (5000.0, 1000.0, 6000.0, 2000.0, 5500.0):
        store.record("room_a", {"room_temp": ts / 1000, "ac_device_power_w": {"climate.a": ts}}, timestamp=ts)

    rows = store.read_detail("room_a", start_ts=4000.0, end_ts=5800.0)

    assert [float(r["timestamp"]) for r in rows] == [5000.0, 5500.0]
    assert [r["ac_device_power_w"] for r in rows] == [{"climate.a": 5000.0}, {"climate.a": 5500.0}]


def test_dehumidifier_columns_round_trip_and_downsample_to_duty_cycle(history_dir):
    store = HistoryStore(history_dir)
    base = 1_000_000.0 - (1_000_000.0 % 300)
    for i, on in enumerate((True, False, True, True)):
        store.record(
            "bath",
            {
                "room_temp": 20.0,
                "mode": "idle",
                "dehumidifier_on": on,
                "dehumidifier_fan": 2,
                "dehumidifier_power_w": 180,
            },
            timestamp=base + i * 60,
        )
    store.record("bath", {"room_temp": 20.0, "mode": "idle"}, timestamp=base + 600)  # room without a unit
    rows = store.read_detail("bath")
    assert [r["dehumidifier_on"] for r in rows] == ["1", "0", "1", "1", ""]
    assert rows[-1]["dehumidifier_fan"] == ""
    avg = store._downsample(rows[:4], bucket_seconds=300)[0]
    assert avg["dehumidifier_on"] == 0.75 and avg["dehumidifier_fan"] == 2.0 and avg["dehumidifier_power_w"] == 180.0


def test_old_history_files_gain_dehumidifier_columns(history_dir):
    os.makedirs(history_dir)
    with open(os.path.join(history_dir, "bath_detail.csv"), "w", newline="") as f:
        f.write("timestamp,room_temp,mode\n1000000.0,20.0,idle\n")
    store = HistoryStore(history_dir)
    store.record("bath", {"room_temp": 21.0, "mode": "idle", "dehumidifier_on": True}, timestamp=1_000_060.0)
    rows = store.read_detail("bath")
    assert rows[0]["dehumidifier_on"] == "" and rows[1]["dehumidifier_on"] == "1"


def test_downsample_sums_the_starts_a_bucket_keeps_only_the_first_mode_of(history_dir):
    store = HistoryStore(history_dir)
    # Two short runs inside 5-min buckets that start idle: the bucket mode hides both
    for i, mode in enumerate(["idle", "heating", "idle", "idle", "cooling", "idle"]):
        store.record("room_a", {"mode": mode}, 600 + i * 100)
    buckets = store._downsample(store.read_detail("room_a"), bucket_seconds=300)
    assert [b["mode"] for b in buckets] == ["idle", "idle"]
    assert [(b["heat_starts"], b["cool_starts"]) for b in buckets] == [(1, 0), (0, 1)]


def test_downsample_keeps_the_extremes_of_the_room_temperature(history_dir):
    store = HistoryStore(history_dir)
    # A short run peaks inside the bucket, its mean hides the peak
    for i, temp in enumerate([21.0, 21.8, 21.3, 20.6, 20.9]):
        store.record("room_a", {"mode": "idle", "room_temp": temp}, 600 + i * 60)
    rows = store.read_detail("room_a")
    assert rows[0]["room_temp_max"] == ""
    (bucket,) = store._downsample(rows, bucket_seconds=300)
    assert bucket["room_temp"] == 21.12
    assert (bucket["room_temp_max"], bucket["room_temp_min"]) == (21.8, 20.6)


def test_downsample_without_room_temperature_has_no_extremes(history_dir):
    store = HistoryStore(history_dir)
    (bucket,) = store._downsample([{"timestamp": "600", "mode": "idle", "room_temp": ""}], bucket_seconds=300)
    assert (bucket["room_temp_max"], bucket["room_temp_min"]) == ("", "")


def test_rotate_keeps_the_starts_in_an_old_history_file(history_dir):
    store = HistoryStore(history_dir)
    os.makedirs(history_dir, exist_ok=True)
    old_fields = DETAIL_FIELDS[: DETAIL_FIELDS.index("heat_starts")]
    now = time.time()
    with open(os.path.join(history_dir, "room_a_history.csv"), "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=old_fields)
        writer.writeheader()
        writer.writerow({"timestamp": now - 5 * 86400, "mode": "heating"})
    base = (now - 3 * 86400) // 300 * 300
    for i, mode in enumerate(["idle", "heating", "idle", "heating"]):
        store.record("room_a", {"mode": mode}, base + i * 100)
    store.rotate("room_a")
    rows = store.read_history("room_a")
    assert rows[0]["heat_starts"] == ""
    assert sum(int(r["heat_starts"]) for r in rows[1:]) == 2


def test_unsafe_room_ids_never_touch_files_outside_the_history_dir(tmp_path):
    """Room ids name the CSV files: an unsafe one reads nothing and writes or deletes nothing (audit item 17)."""
    from custom_components.roommind.utils.history_store import is_safe_area_id

    for bad in ("../x", "a/b", "a\\b", "..", ".", "", "c:x", "x\x00"):
        assert not is_safe_area_id(bad)
    assert is_safe_area_id("living_room")

    base = tmp_path / "history"
    base.mkdir()
    sentinel = tmp_path / "x_detail.csv"
    sentinel.write_text("timestamp,room_temp\n1,20\n")
    store = HistoryStore(str(base))

    assert store.read_detail("../x") == []
    assert store.read_history("../x") == []
    store.record("../x", {"room_temp": 21})
    store.rotate("../x")
    store.remove_room("../x")

    assert sentinel.read_text() == "timestamp,room_temp\n1,20\n"
    assert os.listdir(base) == []
