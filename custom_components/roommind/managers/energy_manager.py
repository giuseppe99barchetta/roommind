"""Adaptive AC energy tracking and prediction for RoomMind."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..utils.device_utils import is_ac_type
from ..utils.sensor_utils import power_to_watts
from ..utils.temp_utils import ha_temp_to_celsius

_MIN_ACTIVE_POWER_W = 10.0
_MIN_SAMPLES_FOR_PREDICTION = 6
_MIN_SAMPLES_FOR_HIGH_CONFIDENCE = 24
_MAX_REASONABLE_POWER_W = 20000.0
_LEARNABLE_ENERGY_MODES = ("heating", "cooling", "dry")
_BUDGET_PEAK_MARGIN = 1.30
_BUDGET_MIN_LEARNED_W = 250.0
_BUDGET_MIN_OBSERVATION_SECONDS = 300.0
_POWER_SENSOR_MAX_AGE_SECONDS = 600.0
# Thermal response is measured between room-sensor reports, never between
# coordinator cycles. At least three reports no more than 15 minutes apart also
# bound every window to 30 minutes.
_THERMAL_WINDOW_MIN_SECONDS = 900.0
_THERMAL_WINDOW_MIN_REPORTS = 3
_THERMAL_REPORT_MAX_GAP_SECONDS = 900.0
_THERMAL_CYCLE_MAX_GAP_SECONDS = 300.0
_THERMAL_REPORT_MAX_FUTURE_SECONDS = 60.0
_THERMAL_MIN_BASELINE_WINDOWS = 12
_THERMAL_LOW_WINDOWS_FOR_ISSUE = 2
# ponytail: covers 0.1 and 0.2 C report steps; coarser sensors need a measured step.
_THERMAL_SENSOR_RESOLUTION_C = 0.2


@dataclass
class _LinearStats:
    """Small online ridge-regression accumulator for one HVAC mode."""

    n: int = 0
    xtx: list[list[float]] = field(default_factory=lambda: [[0.0] * 4 for _ in range(4)])
    xty: list[float] = field(default_factory=lambda: [0.0] * 4)
    observed_max_w: float = 0.0
    first_ts: float | None = None
    last_ts: float | None = None

    def add(self, features: list[float], power_w: float, timestamp: float | None = None) -> None:
        self.n += 1
        self.observed_max_w = max(self.observed_max_w, power_w)
        if timestamp is not None and math.isfinite(timestamp):
            self.first_ts = min(self.first_ts, timestamp) if self.first_ts is not None else timestamp
            self.last_ts = max(self.last_ts, timestamp) if self.last_ts is not None else timestamp
        for i in range(4):
            self.xty[i] += features[i] * power_w
            for j in range(4):
                self.xtx[i][j] += features[i] * features[j]

    def coefficients(self) -> list[float] | None:
        if self.n < _MIN_SAMPLES_FOR_PREDICTION:
            return None
        # Solve (X'X + lambda I)b = X'y with a tiny Gaussian eliminator.
        ridge = 0.15
        a = [row[:] + [self.xty[i]] for i, row in enumerate(self.xtx)]
        for i in range(4):
            a[i][i] += ridge
        for col in range(4):
            pivot = max(range(col, 4), key=lambda r: abs(a[r][col]))
            if abs(a[pivot][col]) < 1e-9:
                return None
            if pivot != col:
                a[col], a[pivot] = a[pivot], a[col]
            div = a[col][col]
            a[col] = [v / div for v in a[col]]
            for row in range(4):
                if row == col:
                    continue
                factor = a[row][col]
                if factor:
                    a[row] = [a[row][k] - factor * a[col][k] for k in range(5)]
        return [a[i][4] for i in range(4)]


@dataclass
class _RateStats:
    """Online average of delivered room-temperature change per hour."""

    n: int = 0
    mean: float = 0.0
    mean_outdoor_delta: float = 0.0

    def add(self, rate: float, outdoor_delta: float) -> None:
        self.n += 1
        self.mean += (rate - self.mean) / self.n
        self.mean_outdoor_delta += (outdoor_delta - self.mean_outdoor_delta) / self.n


@dataclass
class _ThermalWindow:
    """Current observation window and the verdict of the last completed one."""

    reset_ts: float
    cycle_ts: float
    context: tuple[str, float | None]
    anchor_ts: float | None = None
    anchor_temp: float = 0.0
    report_ts: float = 0.0
    reports: int = 0
    cycles: int = 0
    covered: bool = True
    power_sum: float = 0.0
    expected_sum: float = 0.0
    outdoor_sum: float = 0.0
    outdoor_cycles: int = 0
    rate: float | None = None
    low_windows: int = 0
    sufficient: bool = False

    def start(self, timestamp: float, temperature: float) -> None:
        """Anchor a new window on a report, keeping the last verdict."""
        self.anchor_ts = self.report_ts = timestamp
        self.anchor_temp = temperature
        self.reports = 1
        self.cycles = self.outdoor_cycles = 0
        self.covered = True
        self.power_sum = self.expected_sum = self.outdoor_sum = 0.0


@dataclass
class _RoomEnergyState:
    models: dict[str, _LinearStats] = field(default_factory=dict)
    device_models: dict[str, dict[str, _LinearStats]] = field(default_factory=dict)
    last_ts: float | None = None
    last_power_w: float = 0.0
    day_key: str = ""
    energy_today_kwh: float = 0.0
    bootstrapped: bool = False
    rate_models: dict[str, _RateStats] = field(default_factory=dict)
    thermal: _ThermalWindow | None = None


class EnergyManager:
    """Track measured AC power and learn a lightweight per-mode predictor."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._rooms: dict[str, _RoomEnergyState] = {}

    def remove_room(self, area_id: str) -> None:
        self._rooms.pop(area_id, None)

    def needs_bootstrap(self, area_id: str) -> bool:
        return not self._rooms.setdefault(area_id, _RoomEnergyState()).bootstrapped

    @staticmethod
    def _safe_float(value: object) -> float | None:
        try:
            value_f = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return value_f if math.isfinite(value_f) else None

    @staticmethod
    def _features(
        room_temp: float | None,
        target_temp: float | None,
        outdoor_temp: float | None,
        humidity: float | None,
    ) -> list[float]:
        temp_error = abs(room_temp - target_temp) if room_temp is not None and target_temp is not None else 0.0
        outdoor_delta = abs(room_temp - outdoor_temp) if room_temp is not None and outdoor_temp is not None else 0.0
        humidity_excess = max(0.0, (humidity or 50.0) - 50.0) / 10.0
        return [1.0, min(temp_error, 15.0), min(outdoor_delta, 30.0), min(humidity_excess, 5.0)]

    @staticmethod
    def _physical_mode(hass: HomeAssistant, room: dict, fallback: str) -> str:
        states: list[str] = []
        for dev in room.get("devices", []):
            if not is_ac_type(dev):
                continue
            state = hass.states.get(dev.get("entity_id", ""))
            if state is not None and state.state not in ("unknown", "unavailable", "off"):
                states.append(state.state)
        if "dry" in states:
            return "dry"
        if "cool" in states:
            return "cooling"
        if "heat" in states:
            return "heating"
        # Fan-only moves air but does not heat, cool, or dehumidify the room.
        # Treat it as idle for energy analytics so its small electrical draw
        # never becomes a compressor-consumption learning sample or forecast.
        if "fan_only" in states:
            return "idle"
        return fallback

    def read_power_breakdown(self, room: dict) -> tuple[float, int, dict[str, float]]:
        """Read aggregate and per-AC instantaneous power in watts."""
        total = 0.0
        configured = 0
        breakdown: dict[str, float] = {}
        for dev in room.get("devices", []):
            if not is_ac_type(dev):
                continue
            power_eid = dev.get("power_sensor_entity_id")
            if not power_eid:
                continue
            configured += 1
            state = self.hass.states.get(power_eid)
            if state is None or state.state in ("unknown", "unavailable", ""):
                continue
            last_reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
            if isinstance(last_reported, datetime):
                age_s = (datetime.now(UTC) - last_reported.astimezone(UTC)).total_seconds()
                if age_s > _POWER_SENSOR_MAX_AGE_SECONDS or age_s < -60:
                    continue
            value = self._safe_float(state.state)
            if value is None:
                continue
            value = min(max(0.0, power_to_watts(value, state)), _MAX_REASONABLE_POWER_W)
            entity_id = str(dev.get("entity_id") or power_eid)
            breakdown[entity_id] = round(value, 1)
            total += value
        return min(total, _MAX_REASONABLE_POWER_W), configured, breakdown

    @staticmethod
    def _predict_stats(model: _LinearStats | None, features: list[float]) -> tuple[float | None, int]:
        if model is None:
            return None, 0
        coeff = model.coefficients()
        if coeff is None:
            return None, model.n
        prediction = sum(coeff[i] * features[i] for i in range(4))
        ceiling = max(model.observed_max_w * 1.35, 250.0)
        return max(0.0, min(prediction, ceiling, _MAX_REASONABLE_POWER_W)), model.n

    @staticmethod
    def prediction_confidence(prediction: float | None, samples: int) -> str | None:
        """Classify consumption-prediction reliability from learned samples."""
        if prediction is None:
            return None
        if samples < _MIN_SAMPLES_FOR_PREDICTION:
            return "low"
        if samples < _MIN_SAMPLES_FOR_HIGH_CONFIDENCE:
            return "medium"
        return "high"

    def predict_power(
        self,
        area_id: str,
        mode: str,
        room_temp: float | None,
        target_temp: float | None,
        outdoor_temp: float | None,
        humidity: float | None,
        nominal_w: float | None = None,
    ) -> tuple[float | None, int]:
        """Predict aggregate room AC power for analytics and live entities."""
        if mode not in _LEARNABLE_ENERGY_MODES:
            return None, 0
        state = self._rooms.get(area_id)
        features = self._features(room_temp, target_temp, outdoor_temp, humidity)
        prediction, samples = self._predict_stats(state.models.get(mode) if state else None, features)
        if prediction is None and mode in _LEARNABLE_ENERGY_MODES and nominal_w and nominal_w > 0:
            prediction = min(float(nominal_w), _MAX_REASONABLE_POWER_W)
        return prediction, samples

    def predict_device_power(
        self,
        area_id: str,
        mode: str,
        room_temp: float | None,
        target_temp: float | None,
        outdoor_temp: float | None,
        humidity: float | None,
    ) -> dict[str, float]:
        """Predict each configured AC from its own learned consumption model."""
        if mode not in _LEARNABLE_ENERGY_MODES:
            return {}
        state = self._rooms.get(area_id)
        if state is None:
            return {}
        features = self._features(room_temp, target_temp, outdoor_temp, humidity)
        result: dict[str, float] = {}
        for entity_id, models in state.device_models.items():
            model = models.get(mode)
            prediction, _ = self._predict_stats(model, features)
            # Before ridge regression has enough usable samples, keep analytics
            # useful with a conservative observed-power fallback. The learned
            # model replaces this automatically once coefficients are available.
            if prediction is None and model is not None and model.n > 0:
                prediction = model.observed_max_w
            if prediction is not None:
                result[entity_id] = round(prediction, 1)
        return result

    def budget_power_estimate(self, area_id: str, mode: str, nominal_w: float) -> tuple[float, str, int]:
        """Conservatively size an AC start from measured history, or a fallback.

        The household meter supplies *current* headroom; this estimate is used
        only for a prospective AC start. A compressor that is off reads 0 W,
        so instantaneous per-device readings alone cannot size that start.
        Modes have separate peaks because heating/dry can draw differently.
        """
        nominal = self._safe_float(nominal_w)
        fallback = min(max(0.0, nominal or 0.0), _MAX_REASONABLE_POWER_W)
        state = self._rooms.get(area_id)
        model = state.models.get(mode) if state and mode in _LEARNABLE_ENERGY_MODES else None
        observed_seconds = (
            (model.last_ts - model.first_ts)
            if model is not None and model.first_ts is not None and model.last_ts is not None
            else 0.0
        )
        if (
            model is not None
            and model.n >= _MIN_SAMPLES_FOR_PREDICTION
            and observed_seconds >= _BUDGET_MIN_OBSERVATION_SECONDS
            and model.observed_max_w >= _MIN_ACTIVE_POWER_W
        ):
            # Peak, not the ridge regression mean: underestimated start loads
            # could exceed the household limit. Keep 30% surge/headroom margin.
            estimate = max(_BUDGET_MIN_LEARNED_W, model.observed_max_w * _BUDGET_PEAK_MARGIN)
            return round(min(estimate, _MAX_REASONABLE_POWER_W), 1), "learned", model.n
        return fallback, "fallback" if fallback > 0 else "unknown", model.n if model else 0

    def budget_power_w(self, area_id: str, mode: str, nominal_w: float) -> float:
        """Return the wattage to reserve (zero means unknown; block new starts)."""
        return self.budget_power_estimate(area_id, mode, nominal_w)[0]

    def bootstrap(self, area_id: str, rows: list[dict]) -> None:
        state = self._rooms.setdefault(area_id, _RoomEnergyState())
        if state.bootstrapped:
            return
        today = dt_util.now().date()
        today_rows: list[tuple[float, float]] = []
        seen_samples: set[tuple[float, str]] = set()
        for row in rows:
            power = self._safe_float(row.get("ac_power_w"))
            if power is None:
                continue
            mode = str(row.get("energy_mode") or row.get("mode") or "idle")
            ts = self._safe_float(row.get("timestamp"))
            if ts is not None:
                key = (ts, mode)
                if key in seen_samples:
                    continue
                seen_samples.add(key)
            room_temp = self._safe_float(row.get("room_temp"))
            target = self._safe_float(row.get("target_temp"))
            outdoor = self._safe_float(row.get("outdoor_temp"))
            humidity = self._safe_float(row.get("current_humidity"))
            features = self._features(room_temp, target, outdoor, humidity)
            if power >= _MIN_ACTIVE_POWER_W and mode in _LEARNABLE_ENERGY_MODES:
                model = state.models.setdefault(mode, _LinearStats())
                model.add(features, power, ts)
            device_power = row.get("ac_device_power_w")
            if isinstance(device_power, dict) and mode in _LEARNABLE_ENERGY_MODES:
                for entity_id, raw_power in device_power.items():
                    device_w = self._safe_float(raw_power)
                    if device_w is not None and device_w >= _MIN_ACTIVE_POWER_W:
                        state.device_models.setdefault(str(entity_id), {}).setdefault(mode, _LinearStats()).add(
                            features, device_w, ts
                        )
            if ts is not None and dt_util.as_local(dt_util.utc_from_timestamp(ts)).date() == today:
                today_rows.append((ts, power))
        today_rows.sort()
        if len(today_rows) >= 2:
            energy_wh = 0.0
            for (t0, p0), (t1, p1) in zip(today_rows, today_rows[1:], strict=False):
                dt_h = min(max(t1 - t0, 0.0), 900.0) / 3600.0
                energy_wh += (p0 + p1) * 0.5 * dt_h
            state.energy_today_kwh = energy_wh / 1000.0
            state.last_ts, state.last_power_w = today_rows[-1]
        state.day_key = today.isoformat()
        state.bootstrapped = True

    def _read_room_report(self, room: dict) -> tuple[float, float] | None:
        """Return the external room sensor's (timestamp, Celsius) from one state.

        A new timestamp proves a new write to Home Assistant, not a new physical
        measurement: a cloud integration can republish an old value.
        """
        # A climate entity's state is never numeric, so its head sensor is excluded.
        entity_id = str(room.get("temperature_sensor") or "")
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        value = self._safe_float(state.state)
        reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
        if value is None or not isinstance(reported, datetime):
            return None
        return reported.timestamp(), ha_temp_to_celsius(self.hass, value, entity_id=entity_id)

    def _update_thermal_window(
        self,
        state: _RoomEnergyState,
        room: dict,
        room_state: dict,
        *,
        mode: str,
        active: bool,
        target: float | None,
        power_w: float,
        expected_w: float | None,
        outdoor_delta: float | None,
        now: float,
    ) -> _ThermalWindow:
        """Measure the room's thermal response (diagnostics only, never control).

        *expected_w* is None when power is not measured for every AC. Any
        contaminated cycle drops the window and its verdict, not the baseline.
        """
        context = (mode, target)
        window = state.thermal
        report = self._read_room_report(room)
        defrosting = any(
            (ac := self.hass.states.get(dev.get("entity_id", ""))) is not None
            and ac.attributes.get("hvac_action") in ("defrost", "defrosting")
            for dev in room.get("devices", [])
            if is_ac_type(dev)
        )
        if (
            window is None
            or report is None
            or not active
            or mode not in ("heating", "cooling")
            or defrosting
            or window.context != context
            or room_state.get("window_open")
            or room_state.get("window_recovery_progress", 1) < 1
            or not 0 <= now - window.cycle_ts <= _THERMAL_CYCLE_MAX_GAP_SECONDS
            or not -_THERMAL_REPORT_MAX_FUTURE_SECONDS <= now - report[0] <= _THERMAL_REPORT_MAX_GAP_SECONDS
            or (
                window.anchor_ts is not None
                and not 0 <= report[0] - window.report_ts <= _THERMAL_REPORT_MAX_GAP_SECONDS
            )
        ):
            state.thermal = _ThermalWindow(reset_ts=now, cycle_ts=now, context=context)
            return state.thermal

        window.cycle_ts = now
        timestamp, temperature = report
        if window.anchor_ts is None:
            if timestamp > window.reset_ts:
                window.start(timestamp, temperature)
            return window

        window.cycles += 1
        window.covered = window.covered and expected_w is not None
        window.power_sum += power_w
        window.expected_sum += expected_w or 0.0
        if outdoor_delta is not None:
            window.outdoor_sum += outdoor_delta
            window.outdoor_cycles += 1
        if timestamp == window.report_ts:
            return window
        window.report_ts = timestamp
        window.reports += 1
        duration = timestamp - window.anchor_ts
        if duration < _THERMAL_WINDOW_MIN_SECONDS or window.reports < _THERMAL_WINDOW_MIN_REPORTS:
            return window

        hours = duration / 3600.0
        change = temperature - window.anchor_temp
        rate = (change if mode == "heating" else -change) / hours
        power = window.power_sum / window.cycles
        expected = window.expected_sum / window.cycles
        outdoor = window.outdoor_sum / window.outdoor_cycles if window.outdoor_cycles else None
        usable = window.covered and expected > 0 and power >= max(_MIN_ACTIVE_POWER_W, expected * 0.8)
        baseline = state.rate_models.setdefault(mode, _RateStats())
        window.rate = rate
        window.sufficient = (
            usable
            and baseline.n >= _THERMAL_MIN_BASELINE_WINDOWS
            and baseline.mean > 0
            and (outdoor is None or abs(outdoor - baseline.mean_outdoor_delta) <= 4.0)
        )
        low = window.sufficient and rate + _THERMAL_SENSOR_RESOLUTION_C / hours < baseline.mean * 0.5
        window.low_windows = window.low_windows + 1 if low else 0
        # Judge against the earlier baseline, then learn once per window. Flat and
        # negative responses count too, or the baseline drifts optimistic.
        if usable:
            baseline.add(rate, outdoor or 0.0)
        window.start(timestamp, temperature)
        return window

    def update_room(
        self,
        area_id: str,
        room: dict,
        room_state: dict,
        outdoor_temp: float | None,
        *,
        now: float | None = None,
    ) -> dict:
        now_ts = now or time.time()
        state = self._rooms.setdefault(area_id, _RoomEnergyState())
        state.bootstrapped = True
        power_w, configured, device_power = self.read_power_breakdown(room)
        day_key = dt_util.as_local(dt_util.utc_from_timestamp(now_ts)).date().isoformat()
        if state.day_key != day_key:
            state.day_key = day_key
            state.energy_today_kwh = 0.0
            state.last_ts = None
            state.last_power_w = 0.0
        if state.last_ts is not None:
            dt_s = min(max(now_ts - state.last_ts, 0.0), 300.0)
            state.energy_today_kwh += ((state.last_power_w + power_w) * 0.5) * (dt_s / 3600.0) / 1000.0
        state.last_ts = now_ts
        state.last_power_w = power_w

        fallback_mode = str(room_state.get("commanded_mode") or room_state.get("mode") or "idle")
        mode = self._physical_mode(self.hass, room, fallback_mode)
        physical_ac_mode = self._physical_mode(self.hass, room, "idle")
        # Do not teach the AC budget from a TRV heating decision or an offline
        # compressor whose stale power sensor happens to report nonzero watts.
        can_learn_ac = mode in _LEARNABLE_ENERGY_MODES and physical_ac_mode == mode
        room_temp = self._safe_float(room_state.get("current_temp"))
        target = self._safe_float(room_state.get("target_temp"))
        humidity = self._safe_float(room_state.get("current_humidity"))
        outdoor_delta = abs(room_temp - outdoor_temp) if room_temp is not None and outdoor_temp is not None else None
        target_delta = abs(room_temp - target) if room_temp is not None and target is not None else None
        features = self._features(room_temp, target, outdoor_temp, humidity)
        if power_w >= _MIN_ACTIVE_POWER_W and can_learn_ac and configured == len(device_power):
            state.models.setdefault(mode, _LinearStats()).add(features, power_w, now_ts)
        if can_learn_ac:
            for entity_id, measured_w in device_power.items():
                if measured_w >= _MIN_ACTIVE_POWER_W:
                    state.device_models.setdefault(entity_id, {}).setdefault(mode, _LinearStats()).add(
                        features, measured_w, now_ts
                    )

        nominal = self._safe_float(room.get("heat_pump_power_watts"))
        prediction, samples = self.predict_power(area_id, mode, room_temp, target, outdoor_temp, humidity, nominal)
        predicted_devices = self.predict_device_power(area_id, mode, room_temp, target, outdoor_temp, humidity)
        budget_estimates = {}
        for energy_mode in _LEARNABLE_ENERGY_MODES:
            budget_w, budget_source, budget_samples = self.budget_power_estimate(area_id, energy_mode, nominal or 0)
            budget_estimates[energy_mode] = {
                "watts": budget_w,
                "source": budget_source,
                "samples": budget_samples,
            }
        confidence = self.prediction_confidence(prediction, samples)
        metered = configured == len(device_power) == sum(map(is_ac_type, room.get("devices", [])))
        thermal = self._update_thermal_window(
            state,
            room,
            room_state,
            mode=mode,
            active=can_learn_ac,
            target=target,
            power_w=power_w,
            expected_w=prediction if metered else None,
            outdoor_delta=outdoor_delta,
            now=now_ts,
        )
        rate_model = state.rate_models.get(mode)
        inefficient = thermal.low_windows >= _THERMAL_LOW_WINDOWS_FOR_ISSUE

        return {
            "ac_power_w": round(power_w, 1) if configured else None,
            "ac_device_power_w": device_power if configured else {},
            "ac_power_sensors": configured,
            "ac_energy_today_kwh": round(state.energy_today_kwh, 3) if configured else None,
            "energy_mode": mode,
            "predicted_power_w": round(prediction, 1) if prediction is not None else None,
            "predicted_device_power_w": predicted_devices,
            "predicted_energy_1h_kwh": round(prediction / 1000.0, 3) if prediction is not None else None,
            "energy_learning_samples": samples,
            "power_budget_estimates": budget_estimates,
            "energy_prediction_confidence": confidence,
            "ac_thermal_rate_c_per_h": round(thermal.rate, 2) if thermal.rate is not None else None,
            "ac_efficiency_status": "possible_issue" if inefficient else "normal",
            # "normal" also means "no verdict": this tells the two apart.
            "ac_efficiency_evidence": "sufficient" if thermal.sufficient else "insufficient",
            "ac_efficiency_samples": rate_model.n if rate_model else 0,
            "ac_efficiency_reason": "same_power_low_response" if inefficient else None,
            "ac_efficiency_outdoor_delta_c": round(outdoor_delta, 1) if outdoor_delta is not None else None,
            "ac_efficiency_target_delta_c": round(target_delta, 1) if target_delta is not None else None,
        }
