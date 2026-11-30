"""Conservative, room-temperature based fan selection (no HVAC actuation)."""

from __future__ import annotations

import math

MIN_CHANGE_SECONDS = 300
MANUAL_HOLD_SECONDS = 7200
_TIER_LIMITS = (0.5, 1.0, 2.0, 3.0)
_HYSTERESIS = 0.2
_SPEED_RANK = {
    "quiet": 0,
    "silent": 0,
    "low": 1,
    "medium": 2,
    "mid": 2,
    "high": 3,
    "turbo": 4,
}


def choose_heating_fan_mode(
    supported: list[str],
    *,
    temperature: float,
    target: float,
    demand: float,
    rise_per_hour: float | None,
    previous: str | None,
) -> str | None:
    """Select a supported discrete speed; never use the AC head temperature.

    Temperature error dominates. MPC demand and the observed room response
    provide a small correction only, avoiding excessive speed close to target.
    Unknown/vendor-specific speed names are deliberately not guessed.
    """
    if not all(math.isfinite(v) for v in (temperature, target, demand)):
        return None
    speeds = {mode: _SPEED_RANK[mode.lower()] for mode in supported if mode.lower() in _SPEED_RANK}
    if len(set(speeds.values())) < 2:
        return None
    error = max(0.0, target - temperature)
    effective_error = error
    if error >= 0.5:
        effective_error += 0.4 * (max(0.0, min(1.0, demand)) - 0.5)
        if rise_per_hour is not None and math.isfinite(rise_per_hour):
            if rise_per_hour >= 1.0:
                effective_error -= 0.4
            elif rise_per_hour <= 0.1 and error >= 1.0 and demand >= 0.5:
                effective_error += 0.4
    rank = sum(effective_error >= limit for limit in _TIER_LIMITS)
    old_rank = speeds.get(previous) if previous else None
    if old_rank is not None:
        if rank > old_rank and effective_error < _TIER_LIMITS[old_rank] + _HYSTERESIS:
            rank = old_rank
        elif rank < old_rank and effective_error > _TIER_LIMITS[old_rank - 1] - _HYSTERESIS:
            rank = old_rank
    if error < 0.5:
        rank = min(rank, 1)
    return min(speeds, key=lambda mode: (abs(speeds[mode] - rank), speeds[mode], mode))


def limit_fan_mode(supported: list[str], desired: str | None, maximum: str) -> str | None:
    """Select a supported discrete logical speed without exceeding the ceiling."""
    cap = _SPEED_RANK.get(maximum)
    if cap is None:
        return desired
    allowed = {mode: _SPEED_RANK[mode.lower()] for mode in supported if mode.lower() in _SPEED_RANK}
    allowed = {mode: rank for mode, rank in allowed.items() if rank <= cap}
    if not allowed:
        return None
    wanted = _SPEED_RANK.get((desired or "").lower(), cap)
    return max(allowed, key=lambda mode: (min(allowed[mode], wanted), -abs(allowed[mode] - wanted), mode))


class HeatingTrend:
    """Track only consecutive, valid room readings during active heating."""

    def __init__(self) -> None:
        self._samples: dict[str, tuple[float, float]] = {}
        self._rates: dict[str, float] = {}

    def reset(self, area_id: str) -> None:
        self._samples.pop(area_id, None)
        self._rates.pop(area_id, None)

    def update(self, area_id: str, now: float, temperature: float) -> float | None:
        if not math.isfinite(temperature):
            self.reset(area_id)
            return None
        sample = self._samples.get(area_id)
        if sample is None or now - sample[0] > 900:
            self.reset(area_id)
            self._samples[area_id] = (now, temperature)
        elif now - sample[0] >= 300:
            self._rates[area_id] = (temperature - sample[1]) * 3600 / (now - sample[0])
            self._samples[area_id] = (now, temperature)
        return self._rates.get(area_id)
