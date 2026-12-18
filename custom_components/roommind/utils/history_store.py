"""CSV-based rolling history store for RoomMind analytics."""

from __future__ import annotations

import contextlib
import csv
import json
import logging
import os
import time

_LOGGER = logging.getLogger(__name__)

DETAIL_FIELDS = [
    "timestamp",
    "room_temp",
    "current_humidity",
    "outdoor_temp",
    "target_temp",
    "mode",
    "predicted_temp",
    "window_open",
    "heating_power",
    "solar_irradiance",
    "blind_position",
    "cover_reason",
    "device_setpoint",
    "occupancy",
    "energy_mode",
    "ventilation_active",
    "ac_power_w",
    "ac_device_power_w_json",
    "ac_energy_today_kwh",
    "predicted_power_w",
    "predicted_device_power_w_json",
    "predicted_energy_1h_kwh",
    "energy_learning_samples",
    "energy_prediction_confidence",
    "window_open_minutes",
    "window_impact_c",
    "ac_efficiency_status",
    "ac_efficiency_reason",
    "dehumidifier_on",
    "dehumidifier_fan",
    "dehumidifier_power_w",
    # Analytics summary (upstream analytics_stats): targets in force, runs starting at this
    # row (summed per history bucket, which keeps only its first mode) and the extremes of a
    # history bucket (a short run peaks inside it, the bucket mean hides the peak)
    "heat_target",
    "cool_target",
    "heat_starts",
    "cool_starts",
    "room_temp_max",
    "room_temp_min",
    "target_reason",
    "occupancy_mode",  # People, only pets or nobody at home; blank without Pet Comfort Mode
]
# Inputs the room model learned from over each row's interval (analytics backtest); blank when
# the interval cannot be replayed (managers/model_inputs.py) and in the archived history
MODEL_INPUT_FIELDS = ("model_power", "model_solar", "model_residual", "model_occupancy")
DETAIL_FIELDS += MODEL_INPUT_FIELDS
# Adaptive Thermal Comfort: K the heating target in force (heat_target, target_temp) holds above
# the user's own, and the cloud cover in percent; blank for rooms without the feature
COMFORT_FIELDS = ("comfort_offset", "cloud_coverage")
DETAIL_FIELDS += COMFORT_FIELDS
START_FIELDS = {"heating": "heat_starts", "cooling": "cool_starts"}
DETAIL_MAX_AGE = 48 * 3600  # 48 hours
HISTORY_MAX_AGE = 90 * 24 * 3600  # 90 days


def is_safe_area_id(area_id: object) -> bool:
    """Whether *area_id* can name a history file: one plain filename component, nothing more."""
    return (
        isinstance(area_id, str)
        and area_id not in ("", ".", "..")
        and not any(ch in area_id for ch in ("/", "\\", ":", "\x00"))
        and os.path.basename(area_id) == area_id
    )


def _unsafe(area_id: str) -> bool:
    if is_safe_area_id(area_id):
        return False
    _LOGGER.debug("History skipped for unsafe room id %r", area_id)
    return True


def _blank(value: object) -> object:
    return "" if value is None else value


class HistoryStore:
    """Per-room CSV rolling buffer for analytics data."""

    def __init__(self, base_dir: str) -> None:
        self._base_dir = base_dir

    def _ensure_dir(self) -> None:
        os.makedirs(self._base_dir, exist_ok=True)

    def _detail_path(self, area_id: str) -> str:
        return os.path.join(self._base_dir, f"{area_id}_detail.csv")

    def _history_path(self, area_id: str) -> str:
        return os.path.join(self._base_dir, f"{area_id}_history.csv")

    @staticmethod
    def _write_csv_atomic(path: str, rows: list[dict]) -> None:
        """Write rows to a temp file and swap it in, so a crash never truncates the original."""
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            os.replace(tmp_path, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
            raise

    @classmethod
    def _migrate_header(cls, path: str) -> bool:
        """Rewrite CSV with current DETAIL_FIELDS header if columns changed.

        Returns False when the file is still in an old format and must not be appended to.
        """
        if not os.path.isfile(path):
            return True
        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames == DETAIL_FIELDS:
                    return True
                rows = list(reader)
            cls._write_csv_atomic(path, rows)
        except Exception:
            _LOGGER.warning("Could not migrate history file %s, skipping this sample", path, exc_info=True)
            return False
        return True

    def record(self, area_id: str, data: dict, timestamp: float | None = None) -> None:
        """Append a data point to the detail CSV."""
        if _unsafe(area_id):
            return
        self._ensure_dir()
        ts = timestamp or time.time()
        path = self._detail_path(area_id)
        if not self._migrate_header(path):
            return

        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
            if os.path.getsize(path) == 0:
                writer.writeheader()
            writer.writerow(
                {
                    "timestamp": ts,
                    "room_temp": data.get("room_temp", ""),
                    "current_humidity": data.get("current_humidity", ""),
                    "outdoor_temp": data.get("outdoor_temp", ""),
                    "target_temp": data.get("target_temp", ""),
                    "mode": data.get("mode", ""),
                    "predicted_temp": data.get("predicted_temp", ""),
                    "window_open": data.get("window_open", ""),
                    "heating_power": data.get("heating_power", ""),
                    "solar_irradiance": data.get("solar_irradiance", ""),
                    "blind_position": data.get("blind_position", ""),
                    "cover_reason": data.get("cover_reason", ""),
                    "device_setpoint": data.get("device_setpoint", ""),
                    "occupancy": data.get("occupancy", ""),
                    "energy_mode": data.get("energy_mode", ""),
                    "ventilation_active": data.get("ventilation_active", ""),
                    "ac_power_w": data.get("ac_power_w", ""),
                    "ac_device_power_w_json": json.dumps(data.get("ac_device_power_w", {}), separators=(",", ":")),
                    "ac_energy_today_kwh": data.get("ac_energy_today_kwh", ""),
                    "predicted_power_w": data.get("predicted_power_w", ""),
                    "predicted_device_power_w_json": json.dumps(
                        data.get("predicted_device_power_w", {}), separators=(",", ":")
                    ),
                    "predicted_energy_1h_kwh": data.get("predicted_energy_1h_kwh", ""),
                    "energy_learning_samples": data.get("energy_learning_samples", ""),
                    "energy_prediction_confidence": data.get("energy_prediction_confidence", ""),
                    "window_open_minutes": data.get("window_open_minutes", ""),
                    "window_impact_c": data.get("window_impact_c", ""),
                    "ac_efficiency_status": data.get("ac_efficiency_status", ""),
                    "ac_efficiency_reason": data.get("ac_efficiency_reason", ""),
                    # on/off as 1/0 so the 5-minute downsample averages it into a duty cycle
                    "dehumidifier_on": ""
                    if data.get("dehumidifier_on") is None
                    else int(bool(data["dehumidifier_on"])),
                    "dehumidifier_fan": _blank(data.get("dehumidifier_fan")),
                    "dehumidifier_power_w": _blank(data.get("dehumidifier_power_w")),
                    "heat_target": _blank(data.get("heat_target")),
                    "cool_target": _blank(data.get("cool_target")),
                    "target_reason": data.get("target_reason") or "",
                    "occupancy_mode": data.get("occupancy_mode") or "",
                    **{key: _blank(data.get(key)) for key in MODEL_INPUT_FIELDS},
                    **{key: _blank(data.get(key)) for key in (*MODEL_INPUT_FIELDS, *COMFORT_FIELDS)},
                }
            )

    def read_detail(
        self,
        area_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read detail CSV rows, optionally filtered by age or timestamp range."""
        if _unsafe(area_id):
            return []
        return self._read_csv(self._detail_path(area_id), max_age, start_ts, end_ts)

    def read_history(
        self,
        area_id: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read history CSV rows."""
        if _unsafe(area_id):
            return []
        return self._read_csv(self._history_path(area_id), max_age, start_ts, end_ts)

    def _read_csv(
        self,
        path: str,
        max_age: float | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
    ) -> list[dict]:
        """Read CSV rows with safe timestamp parsing."""
        if not os.path.isfile(path):
            return []
        cutoff_start: float | None = None
        if start_ts is not None:
            cutoff_start = start_ts
        elif max_age is not None:
            cutoff_start = time.time() - max_age
        filtering = cutoff_start is not None or end_ts is not None
        rows = []
        with open(path, newline="") as f:
            # Filter before decoding JSON. Scan the whole file: rows are not guaranteed to be sorted.
            for row in csv.DictReader(f):
                if filtering:
                    try:
                        ts = float(row["timestamp"])
                    except (ValueError, TypeError, KeyError):
                        continue  # skip rows with corrupt timestamps
                    if (cutoff_start is not None and ts < cutoff_start) or (end_ts is not None and ts > end_ts):
                        continue
                # Keep the CSV compact, but restore per-device power maps for consumers
                # that rebuild their learned models after a Home Assistant restart.
                for json_key, value_key in (
                    ("ac_device_power_w_json", "ac_device_power_w"),
                    ("predicted_device_power_w_json", "predicted_device_power_w"),
                ):
                    try:
                        value = json.loads(row.get(json_key, ""))
                    except (TypeError, ValueError, json.JSONDecodeError):
                        value = {}
                    row[value_key] = value if isinstance(value, dict) else {}
                rows.append(row)
        return rows

    def rotate(self, area_id: str) -> None:
        """Downsample old detail rows to history, trim both files."""
        if _unsafe(area_id):
            return
        now = time.time()
        # Read detail, split into keep (< 48h) and archive (>= 48h)
        detail_rows = self.read_detail(area_id)
        cutoff = now - DETAIL_MAX_AGE
        keep = []
        archive = []
        for r in detail_rows:
            try:
                ts = float(r["timestamp"])
            except (ValueError, TypeError, KeyError):
                continue
            if ts >= cutoff:
                keep.append(r)
            else:
                archive.append(r)

        # Downsample archive to 5-min buckets and append to history
        if archive:
            downsampled = self._downsample(archive, bucket_seconds=300)
            if not self._append_history(area_id, downsampled):
                return  # keep the archive rows in the detail file for the next rotation

        # Rewrite detail with only recent rows
        self._rewrite_csv(self._detail_path(area_id), keep)

        # Trim history older than 90 days
        history_rows = self.read_history(area_id)
        history_cutoff = now - HISTORY_MAX_AGE
        trimmed = [r for r in history_rows if self._safe_ts(r) >= history_cutoff]
        if len(trimmed) < len(history_rows):
            self._rewrite_csv(self._history_path(area_id), trimmed)

    def remove_room(self, area_id: str) -> None:
        """Delete all history files for a room."""
        if _unsafe(area_id):
            return
        for path in (self._detail_path(area_id), self._history_path(area_id)):
            if os.path.isfile(path):
                os.remove(path)

    def _downsample(self, rows: list[dict], bucket_seconds: int) -> list[dict]:
        """Average rows into time buckets."""
        if not rows:
            return []
        buckets: dict[int, list[dict]] = {}
        starts: dict[int, dict[str, int]] = {}
        for i, row in enumerate(rows):
            ts = float(row["timestamp"])
            bucket_key = int(ts // bucket_seconds)
            buckets.setdefault(bucket_key, []).append(row)
            counts = starts.setdefault(bucket_key, dict.fromkeys(START_FIELDS.values(), 0))
            for run, key in START_FIELDS.items():
                counts[key] += self._row_starts(row, rows[i - 1] if i else None, run, key)

        result = []
        for bucket_key in sorted(buckets):
            bucket = buckets[bucket_key]
            avg_row = {
                "timestamp": bucket_key * bucket_seconds,
                "mode": bucket[0]["mode"],
                "energy_mode": bucket[0].get("energy_mode", ""),
                "ventilation_active": bucket[0].get("ventilation_active", ""),
                "window_open": bucket[0].get("window_open", ""),
                "device_setpoint": bucket[0].get("device_setpoint", ""),
                "target_reason": bucket[0].get("target_reason", ""),
                "occupancy_mode": bucket[0].get("occupancy_mode", ""),
                "ac_device_power_w_json": bucket[-1].get("ac_device_power_w_json", "{}"),
                "predicted_device_power_w_json": bucket[-1].get("predicted_device_power_w_json", "{}"),
            }
            for field in (
                "room_temp",
                "outdoor_temp",
                "target_temp",
                "predicted_temp",
                "heating_power",
                "solar_irradiance",
                "blind_position",
                "current_humidity",
                "ac_power_w",
                "ac_energy_today_kwh",
                "predicted_power_w",
                "predicted_energy_1h_kwh",
                "energy_learning_samples",
                "window_open_minutes",
                "window_impact_c",
                "dehumidifier_on",
                "dehumidifier_fan",
                "dehumidifier_power_w",
                "heat_target",
                "cool_target",
                *COMFORT_FIELDS,
            ):
                vals = []
                for r in bucket:
                    v = r.get(field, "")
                    if v != "":
                        try:
                            vals.append(float(v))
                        except (ValueError, TypeError):
                            pass
                avg_row[field] = round(sum(vals) / len(vals), 2) if vals else ""
            # A row's inputs belong to the interval that ends at it, which a 5-minute bucket
            # stamped at its start no longer marks: archived rows are not replayed (backtest)
            avg_row.update(dict.fromkeys(MODEL_INPUT_FIELDS, ""))
            avg_row["energy_prediction_confidence"] = bucket[-1].get("energy_prediction_confidence", "")
            avg_row["ac_efficiency_status"] = bucket[-1].get("ac_efficiency_status", "")
            temps = [t for r in bucket if (t := self._float(r.get("room_temp", ""))) is not None]
            avg_row["room_temp_max"] = max(temps) if temps else ""
            avg_row["room_temp_min"] = min(temps) if temps else ""
            avg_row.update(starts[bucket_key])
            result.append(avg_row)
        return result

    @staticmethod
    def _float(value: str) -> float | None:
        if value == "":
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _row_starts(row: dict, previous: dict | None, run: str, key: str) -> int:
        """Runs of ``run`` starting at ``row``; rows from before the column compare to the row before."""
        try:
            return int(row.get(key, ""))
        except (ValueError, TypeError):
            return int(row.get("mode") == run and previous is not None and previous.get("mode") != run)

    @staticmethod
    def _safe_ts(row: dict) -> float:
        """Return timestamp as float, or 0.0 on failure."""
        try:
            return float(row["timestamp"])
        except (ValueError, TypeError, KeyError):
            return 0.0

    def _append_history(self, area_id: str, rows: list[dict]) -> bool:
        """Append downsampled rows; False when the file could not be brought to the current header."""
        self._ensure_dir()
        path = self._history_path(area_id)
        # An older history file gets the new columns first, else its rows would be misread
        if not self._migrate_header(path):
            return False
        file_exists = os.path.isfile(path)
        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
            if not file_exists:
                writer.writeheader()
            writer.writerows(rows)
        return True

    def _rewrite_csv(self, path: str, rows: list[dict]) -> None:
        self._ensure_dir()
        self._write_csv_atomic(path, rows)
