"""Small, deterministic helpers for RoomMind comfort features."""

from __future__ import annotations

import math
from collections import deque
from typing import Any, NamedTuple

from ..const import (
    COMFORT_BAND_K,
    COMFORT_GAP_CAP_MINUTES,
    COMFORT_HISTORY_MINUTES,
    COMFORT_MIN_HISTORY_MINUTES,
    COMFORT_STABLE_STD_K,
    COMFORT_TARGET_STEP_K,
    MOLD_SURFACE_RH_EARLY,
)

HUMIDITY_FALLBACK_LIMIT = 60.0  # RH % above which air counts as damp when no humidity target is set

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "work": {"heat_target": 21.0, "cool_target": 25.0, "humidity_target": 55.0, "fan_mode": "auto"},
    "sleep": {"heat_target": 19.5, "cool_target": 26.0, "humidity_target": 55.0, "fan_mode": "low"},
    "guests": {"heat_target": 21.5, "cool_target": 24.5, "humidity_target": 50.0, "fan_mode": "auto"},
    "away": {"heat_target": 17.0, "cool_target": 28.0, "humidity_target": 60.0, "fan_mode": "low"},
}
_PROFILE_TARGET_KEYS = ("heat_target", "cool_target", "humidity_target")


def _effective_profiles(room: dict) -> dict[str, dict[str, Any]]:
    """Return the default profiles merged with the room's customisations."""
    profiles = {key: dict(value) for key, value in DEFAULT_PROFILES.items()}
    for key, value in (room.get("comfort_profiles") or {}).items():
        if isinstance(value, dict):
            profiles[key] = {**profiles.get(key, {}), **value}
    return profiles


def active_profile(room: dict) -> dict[str, Any] | None:
    """Return the selected profile, including safe defaults for old rooms."""
    profile_id = room.get("active_profile", "")
    if not profile_id:
        return None
    profile = _effective_profiles(room).get(profile_id)
    return profile if isinstance(profile, dict) else None


def profile_targets(room: dict) -> dict[str, dict[str, float]]:
    """Return the numeric targets each built-in profile applies to this room."""
    return {
        profile_id: {key: profile[key] for key in _PROFILE_TARGET_KEYS if key in profile}
        for profile_id, profile in _effective_profiles(room).items()
        if profile_id in DEFAULT_PROFILES
    }


# Penalty while CO2/VOC is over the room's threshold (#267)
STALE_AIR_PENALTY = 10
BELOW_TARGET_MAX_PENALTY = 20  # a room outside its comfort band the whole window
STABILITY_MAX_PENALTY = 10
OFTEN_OUTSIDE_SHARE = 0.1


class ComfortHistorySummary(NamedTuple):
    """The last hours of a room, as the score sees them."""

    minutes: float  # time the history covers (gaps excluded)
    outside_share: float  # share of that time outside the comfort band
    stability_minutes: float  # time since the last target change
    stability_std: float  # temperature spread (K) over that time


class ComfortHistory:
    """Samples of a room while it is meant to be at its target; time is passed in (seconds)."""

    def __init__(self) -> None:
        self._samples: deque[tuple[float, float, float | None, float | None]] = deque()

    def add(self, now: float, temp: float, heat: float | None, cool: float | None) -> None:
        self._samples.append((now, temp, heat, cool))
        horizon = now - COMFORT_HISTORY_MINUTES * 60
        while self._samples and self._samples[0][0] < horizon:
            self._samples.popleft()

    def seed(self, rows: list[dict], now: float) -> None:
        """Fill in from saved history rows (CSV strings, oldest first) so a restart keeps the score's past.

        shortcut: force-off and disabled-climate stretches are not in the rows, so they count here.
        """
        horizon = now - COMFORT_HISTORY_MINUTES * 60
        first_live = self._samples[0][0] if self._samples else math.inf
        older = []
        for row in rows:
            ts, temp = _num(row.get("timestamp")), _num(row.get("room_temp"))
            if ts is None or temp is None or not horizon <= ts < first_live:
                continue
            if row.get("window_open") in ("True", "true", "1"):
                continue
            older.append((ts, temp, _num(row.get("heat_target")), _num(row.get("cool_target"))))
        self._samples.extendleft(reversed(older))

    def summary(self, now: float) -> ComfortHistorySummary:
        horizon = now - COMFORT_HISTORY_MINUTES * 60
        samples = [s for s in self._samples if s[0] >= horizon]
        cap = COMFORT_GAP_CAP_MINUTES * 60
        total = outside = 0.0
        # Stability: only since the last target step, so a schedule's warm-up is not "unstable"
        window: list[tuple[float, float]] = []  # (weight, temp)
        for i, (t, temp, heat, cool) in enumerate(samples):
            end = samples[i + 1][0] if i + 1 < len(samples) else now
            weight = max(0.0, min(end - t, cap))
            # A target step or a gap (window open, room off) starts the stability window over
            if i and (_target_moved(samples[i - 1], heat, cool) or t - samples[i - 1][0] > cap):
                window = []
            window.append((weight, temp))
            total += weight
            if (heat is not None and temp < heat - COMFORT_BAND_K) or (
                cool is not None and temp > cool + COMFORT_BAND_K
            ):
                outside += weight
        weight_sum = sum(w for w, _ in window)
        std = 0.0
        if weight_sum > 0:
            mean = sum(w * temp for w, temp in window) / weight_sum
            std = math.sqrt(sum(w * (temp - mean) ** 2 for w, temp in window) / weight_sum)
        return ComfortHistorySummary(total / 60, outside / total if total else 0.0, weight_sum / 60, std)


def _num(value: object) -> float | None:
    try:
        return float(value) if value not in (None, "") else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _target_moved(
    previous: tuple[float, float, float | None, float | None], heat: float | None, cool: float | None
) -> bool:
    return any(
        (old is None) != (new is None)
        or (old is not None and new is not None and abs(old - new) > COMFORT_TARGET_STEP_K)
        for old, new in ((previous[2], heat), (previous[3], cool))
    )


def _history_factors(history: ComfortHistorySummary) -> dict[str, dict[str, int | str]]:
    """The two factors a room's recent hours add to its score."""
    if history.minutes < COMFORT_MIN_HISTORY_MINUTES:
        below: dict[str, int | str] = {"penalty": 0, "status": "unknown"}
    else:
        below = {
            "penalty": round(BELOW_TARGET_MAX_PENALTY * history.outside_share),
            "status": "often" if history.outside_share >= OFTEN_OUTSIDE_SHARE else "ok",
        }
    if history.stability_minutes < COMFORT_MIN_HISTORY_MINUTES:
        stability: dict[str, int | str] = {"penalty": 0, "status": "unknown"}
    else:
        penalty = min(STABILITY_MAX_PENALTY, round(max(0.0, history.stability_std - COMFORT_STABLE_STD_K) * 20))
        stability = {"penalty": penalty, "status": "unstable" if penalty else "stable"}
    return {"below_target": below, "stability": stability}


def comfort_data_quality(
    *,
    current_temp: float | None,
    has_external_sensor: bool,
    stale: bool,
    counted: bool,
    history_minutes: float,
    humidity: float | None,
) -> dict[str, Any]:
    """How far the score can be trusted: good, limited or poor, and why."""
    reasons: list[str] = []
    if current_temp is None:
        reasons.append("no_temperature")
    else:
        if not has_external_sensor:
            reasons.append("device_sensor")  # the thermostat's or AC's own reading
        if stale:
            reasons.append("stale_sensor")
        if counted and history_minutes < COMFORT_MIN_HISTORY_MINUTES:
            reasons.append("short_history")
    level = "poor" if "no_temperature" in reasons else "limited" if reasons else "good"
    if humidity is None:
        reasons.append("no_humidity")  # named, but the temperature data still decides the level
    return {"level": level, "reasons": reasons}


def calculate_comfort_score(
    *,
    current_temp: float | None,
    heat_target: float | None,
    cool_target: float | None,
    humidity: float | None,
    humidity_target: float | None,
    window_open: bool,
    mold_risk_level: str | None,
    anomalies: list[dict[str, str]] | None = None,
    mold_surface_rh: float | None = None,
    air_bad_reason: str | None = None,
    history: ComfortHistorySummary | None = None,
    data_quality: dict[str, Any] | None = None,
    base_heat_target: float | None = None,
    adaptive: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score a room from 0 to 100 using only available measurements.

    ``target`` says whether the setpoint is reached, apart from the comfort estimate;
    ``history`` adds how the last hours went; ``data_quality`` says how far to trust it all.

    With an *adaptive* offset in force ``heat_target`` is the raised target and the one that
    counts. The estimated operative temperature behind it is only reported: it describes the
    same shortfall and must not cost points a second time.
    """
    score = 100.0
    factors: dict[str, int] = {}
    breakdown: dict[str, dict[str, int | str]] = {}
    target: dict[str, Any] = {"status": "unknown", "distance": None}
    if current_temp is None:
        penalty = 25
        score -= penalty
        factors["temperature"] = 0
        breakdown["temperature"] = {"penalty": penalty, "status": "unavailable"}
    else:
        distance = 0.0
        status = "on_target"
        if heat_target is not None and current_temp < heat_target:
            distance = heat_target - current_temp
            status = "below_target"
        elif cool_target is not None and current_temp > cool_target:
            distance = current_temp - cool_target
            status = "above_target"
        penalty = min(45, round(distance * 18))
        if heat_target is not None or cool_target is not None:  # no target: nothing to reach
            target = {
                "status": {"below_target": "below", "above_target": "above"}.get(status, "reached"),
                "distance": round(distance, 1),
            }
        score -= penalty
        factors["temperature"] = 100 - penalty
        breakdown["temperature"] = {"penalty": penalty, "status": status}
    if humidity is not None and humidity_target is not None:
        penalty = min(25, round(abs(humidity - humidity_target) * 2.5))
        score -= penalty
        factors["humidity"] = 100 - penalty
        breakdown["humidity"] = {
            "penalty": penalty,
            "status": "below_target"
            if humidity < humidity_target
            else "above_target"
            if humidity > humidity_target
            else "on_target",
        }
    elif humidity is not None and humidity > HUMIDITY_FALLBACK_LIMIT:
        # No comfort target: still penalise clearly damp air.
        penalty = min(25, round((humidity - HUMIDITY_FALLBACK_LIMIT) * 2.5))
        score -= penalty
        factors["humidity"] = 100 - penalty
        breakdown["humidity"] = {"penalty": penalty, "status": "above_target"}
    else:
        breakdown["humidity"] = {"penalty": 0, "status": "unavailable"}
    if window_open:
        score -= 15
        factors["window"] = 0
    breakdown["window"] = {"penalty": 15 if window_open else 0, "status": "open" if window_open else "closed"}
    risk_penalty = {"warning": 10, "critical": 25}.get(mold_risk_level or "", 0)
    status = mold_risk_level or "ok"
    if not risk_penalty and mold_surface_rh is not None and mold_surface_rh >= MOLD_SURFACE_RH_EARLY:
        risk_penalty, status = 5, "elevated"  # walls approaching warning, before the level flips
    if air_bad_reason:
        # Stale air (CO2/VOC over threshold) on top of a mold risk; the mold status stays shown
        if not risk_penalty:
            status = f"stale_{air_bad_reason}"
        risk_penalty += STALE_AIR_PENALTY
    score -= risk_penalty
    if risk_penalty:
        factors["air_quality"] = 100 - risk_penalty
    breakdown["air_quality"] = {"penalty": risk_penalty, "status": status}
    anomaly_penalty = min(20, 5 * len(anomalies or []))
    score -= anomaly_penalty
    breakdown["anomalies"] = {"penalty": anomaly_penalty, "status": "active" if anomaly_penalty else "none"}
    if history is not None:
        for factor, detail in _history_factors(history).items():
            breakdown[factor] = detail
            if detail["penalty"]:
                score -= int(detail["penalty"])
                factors[factor] = 100 - int(detail["penalty"])
    result: dict[str, Any] = {
        "score": max(0, min(100, round(score))),
        "label": "excellent" if score >= 85 else "good" if score >= 70 else "fair" if score >= 50 else "poor",
        "factors": factors,
        "breakdown": breakdown,
        "target": target,
    }
    if data_quality is not None:
        result["data_quality"] = data_quality
    if adaptive is not None and adaptive["active"] and current_temp is not None and base_heat_target is not None:
        result["adaptive"] = {
            "offset": adaptive["offset"],
            "confidence": adaptive["confidence"],
            "operative_estimate": adaptive["operative_estimate"],
            "base_target_reached": current_temp >= base_heat_target,
        }
    return result


def energy_suggestions(
    *,
    heating_minutes: float,
    cooling_minutes: float,
    target_error_c: float | None,
    has_power_sensor: bool,
) -> list[str]:
    """Return concise, evidence-based energy suggestions for one room."""
    suggestions: list[str] = []
    if not has_power_sensor:
        suggestions.append("Aggiungi un sensore di potenza per misurare consumi e costi reali.")
    if heating_minutes + cooling_minutes >= 8 * 60:
        suggestions.append("Molte ore di climatizzazione: prova un profilo Eco o un setpoint meno estremo.")
    if target_error_c is not None and abs(target_error_c) >= 1.5:
        suggestions.append(
            "Il setpoint viene raggiunto con difficolta: controlla finestre, sensore e potenza del climatizzatore."
        )
    return suggestions
