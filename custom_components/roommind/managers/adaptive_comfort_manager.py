"""Adaptive Thermal Comfort: per-room state, and when the offset applies.

One object per room and cycle answers for the live target and for every block of the MPC
look-ahead with the same rules, so the planner never prepares for a target the room will not ask
for. The formulas are in control/adaptive_comfort.py.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import (
    ADAPTIVE_COMFORT_MAX_OFFSET_LIMIT,
    ADAPTIVE_COMFORT_MAX_SENSITIVITY,
    CLIMATE_MODE_COOL_ONLY,
    DEFAULT_ADAPTIVE_COMFORT_DEADBAND,
    DEFAULT_ADAPTIVE_COMFORT_MAX_OFFSET,
    DEFAULT_ADAPTIVE_COMFORT_RATE,
    DEFAULT_ADAPTIVE_COMFORT_SMOOTHING_MINUTES,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_HEAT,
    DEFAULT_OUTDOOR_HEATING_MAX,
    SINGLE_POINT_DEADBAND,
    TARGET_REASON_OVERRIDE,
    TARGET_REASON_VACATION,
    TargetTemps,
)
from ..control.adaptive_comfort import (
    CONFIDENCE_FACTOR,
    SKY_CONDITION,
    SKY_IRRADIANCE,
    SKY_NONE,
    OffsetState,
    Stabiliser,
    exposure_factor,
    operative_drop,
    radiant_offset,
    solar_deficit,
    solar_offset,
    step,
)
from ..control.solar import cloud_attenuation, estimate_solar_ghi, solar_position
from ..utils.mold_utils import smooth_outdoor
from ..utils.night_mode import night_progress
from ..utils.temp_utils import ha_temp_to_celsius
from .weather_manager import SKY_STALE_SECONDS, SkyReading, WeatherManager

PLAN_STEP_S = 300.0
FORECAST_TRUST_S = 12 * 3600.0  # a forecast this far ahead no longer raises a target
PERSISTENCE_TRUST_S = 3 * 3600.0  # the same without a forecast: the sky of now goes on
MAX_STEP_S = 3600.0
STATE_MAX_AGE_S = 3600.0  # a saved state older than this starts from zero
MIN_CLEAR_SKY = 50.0  # W/m² below which measured / clear says nothing about the sky

EXPOSURES = {
    "north": 0.0,
    "north_east": 45.0,
    "east": 90.0,
    "south_east": 135.0,
    "south": 180.0,
    "south_west": 225.0,
    "west": 270.0,
    "north_west": 315.0,
}


def is_enabled(room: dict, settings: dict) -> bool:
    """The room's own choice, else the global switch."""
    mode = room.get("adaptive_comfort_mode", "global")
    if room.get("is_outdoor") or mode == "off":
        return False
    return mode == "on" or bool(settings.get("adaptive_comfort_enabled", False))


def _within(value: Any, default: float, low: float, high: float) -> float:
    return max(low, min(high, float(default if value is None else value)))


def _orientations(room: dict) -> list[float]:
    exposure = EXPOSURES.get(room.get("adaptive_comfort_exposure", "auto"))
    if exposure is not None:
        return [exposure]
    return [float(azimuth) for azimuth in (room.get("cover_orientations") or {}).values()]


class _Config(NamedTuple):
    limit: float
    sensitivity: float
    orientations: list[float]
    solar: bool
    radiant: bool
    forecast: bool
    tuning: Stabiliser

    @classmethod
    def read(cls, room: dict, settings: dict) -> _Config:
        limit = room.get("adaptive_comfort_max_offset")
        if limit is None:
            limit = settings.get("adaptive_comfort_max_offset")
        return cls(
            limit=_within(limit, DEFAULT_ADAPTIVE_COMFORT_MAX_OFFSET, 0.0, ADAPTIVE_COMFORT_MAX_OFFSET_LIMIT),
            sensitivity=_within(room.get("adaptive_comfort_sensitivity"), 1.0, 0.0, ADAPTIVE_COMFORT_MAX_SENSITIVITY),
            orientations=_orientations(room),
            solar=bool(settings.get("adaptive_comfort_solar_enabled", True)),
            radiant=bool(settings.get("adaptive_comfort_radiant_enabled", False)),
            forecast=bool(settings.get("adaptive_comfort_forecast_enabled", True)),
            tuning=Stabiliser(
                60
                * _within(
                    settings.get("adaptive_comfort_smoothing_minutes"),
                    DEFAULT_ADAPTIVE_COMFORT_SMOOTHING_MINUTES,
                    5.0,
                    240.0,
                ),
                _within(settings.get("adaptive_comfort_rate"), DEFAULT_ADAPTIVE_COMFORT_RATE, 0.1, 3.0),
                _within(settings.get("adaptive_comfort_deadband"), DEFAULT_ADAPTIVE_COMFORT_DEADBAND, 0.1, 0.5),
            ),
        )


class RoomComfort:
    """A room's offset in this cycle, now and over the planning horizon."""

    def __init__(
        self,
        manager: AdaptiveComfortManager,
        area_id: str,
        room: dict,
        settings: dict,
        *,
        now: float,
        shading: float,
        blocked: str | None,
        in_comfort_block: Callable[[float], bool] | None,
    ) -> None:
        self._manager = manager
        self._room = room
        self._settings = settings
        self._now = now
        self._shading = shading
        self._blocked = blocked
        self._in_comfort_block = in_comfort_block
        self._config = _Config.read(room, settings)
        self._surface = manager.read_surface(room)
        self._outdoor = manager.outdoor_smoothed
        sky = manager.sky
        self.confidence = self._confidence(sky)
        self.clear_sky = manager.clear_sky(now)
        self._transmission = self._sky_transmission(sky)
        self._measured = sky.source == SKY_IRRADIANCE
        self.actual = (
            None
            if sky.source == SKY_NONE
            else (sky.irradiance if sky.irradiance is not None else self.clear_sky * (self._transmission or 0.0))
        )
        self.deficit = (
            None if self.actual is None else solar_deficit(self.clear_sky, self.actual, measured=self._measured)
        )
        solar, ceiling = self._solar(now, self.deficit or 0.0, CONFIDENCE_FACTOR[self.confidence])
        previous, dt = manager.previous(area_id, now)
        state = step(
            previous,
            solar=solar,
            radiant=self._radiant(self._heat_reference(), self._outdoor),
            solar_ceiling=ceiling,
            limit=self._config.limit,
            dt_s=dt,
            tuning=self._config.tuning,
        )
        manager.remember(area_id, state, now)
        self._path = [state]

    def _confidence(self, sky: SkyReading) -> str:
        if sky.source == SKY_NONE:
            return "none"
        if sky.source == SKY_CONDITION:
            return "low"
        return "high" if sky.source == SKY_IRRADIANCE and self._config.orientations else "medium"

    def _sky_transmission(self, sky: SkyReading) -> float | None:
        """Share of the clear-sky irradiance that gets through now, to carry into the next hours."""
        if sky.cloud is not None:
            return cloud_attenuation(sky.cloud)
        if sky.irradiance is not None and self.clear_sky >= MIN_CLEAR_SKY:
            return min(1.0, sky.irradiance / self.clear_sky)
        return None

    def _heat_reference(self) -> float:
        return float(self._room.get("comfort_heat", DEFAULT_COMFORT_HEAT))

    def _solar(self, ts: float, deficit: float, confidence: float) -> tuple[float, float]:
        """The offset wanted for *deficit* and the most the sun at *ts* can account for."""
        if not self._config.solar:
            return 0.0, 0.0
        clear = self._manager.clear_sky(ts)
        if clear <= 0.0:
            return 0.0, 0.0
        elevation, azimuth = self._manager.sun(ts)
        exposure = exposure_factor(elevation, azimuth, self._config.orientations)

        def offset(missing: float, trust: float) -> float:
            return solar_offset(
                missing,
                exposure=exposure,
                shading=self._shading,
                sensitivity=self._config.sensitivity,
                confidence=trust,
            )

        return offset(deficit, confidence), offset(clear, 1.0)

    def _radiant(self, target: float, outdoor: float | None) -> float:
        if not self._config.radiant:
            return 0.0
        return radiant_offset(target, outdoor, self._surface, self._config.sensitivity)

    # -- Over time --

    def _extend(self) -> None:
        """Add one planning step: the same smoothing, fed with the forecast of that hour."""
        lead = len(self._path) * PLAN_STEP_S
        ts = self._now + lead
        hour = self._manager.weather.forecast_hour(ts) if self._config.forecast else None
        transmission, trust = self._transmission, CONFIDENCE_FACTOR[self.confidence]
        measured = self._measured
        # No sky now (missing or too old): the plan fades out like the live offset, forecast or not.
        if hour is not None and hour.cloud is not None and self.confidence != "none":
            transmission, measured = cloud_attenuation(hour.cloud), False
            trust = CONFIDENCE_FACTOR["low" if hour.guessed else "medium"]
            trust *= max(0.0, 1.0 - lead / FORECAST_TRUST_S)
        else:
            trust *= max(0.0, 1.0 - lead / PERSISTENCE_TRUST_S)
        if hour is not None and hour.temperature is not None and self._outdoor is not None:
            self._outdoor = smooth_outdoor(self._outdoor, ts - PLAN_STEP_S, hour.temperature, ts)
        deficit = 0.0
        if transmission is not None:
            clear = self._manager.clear_sky(ts)
            deficit = solar_deficit(clear, clear * transmission, measured=measured)
        solar, ceiling = self._solar(ts, deficit, trust)
        self._path.append(
            step(
                self._path[-1],
                solar=solar,
                radiant=self._radiant(self._heat_reference(), self._outdoor),
                solar_ceiling=ceiling,
                limit=self._config.limit,
                dt_s=PLAN_STEP_S,
                tuning=self._config.tuning,
            )
        )

    def _available(self, ts: float) -> float:
        """The offset at *ts*, whether the room may use it or not."""
        index = max(0, int((ts - self._now) / PLAN_STEP_S + 1e-6))
        while len(self._path) <= index:
            self._extend()
        return self._path[index].applied

    def _night(self, ts: float) -> float:
        room = self._room
        if not room.get("night_mode_enabled", False):
            return 0.0
        return night_progress(
            dt_util.as_local(dt_util.utc_from_timestamp(ts)),
            str(room.get("night_start", "22:00")),
            str(room.get("night_end", "07:00")),
            int(room.get("night_ramp_minutes", 60) or 0),
        )

    def suppression(self, ts: float, heat: float | None) -> str | None:
        """Why the offset may not apply at *ts* to a base target of *heat*, or None."""
        if self._blocked is not None:
            return self._blocked
        if heat is None:
            return "off"
        room = self._room
        until = room.get("override_until")
        if (room.get("override_heat") is not None or room.get("override_cool") is not None) and (
            until is None or ts < until
        ):
            return "override"
        vacation = self._settings.get("vacation_until")
        if vacation is not None and ts < vacation and self._settings.get("vacation_temp") is not None:
            return "vacation"
        if self._night(ts) >= 1.0:
            return "night"
        profile = room.get("active_profile", "")
        if profile:
            return "not_comfort" if profile == "away" else None
        if self._in_comfort_block is None:
            return None
        # A block nearer to eco than to comfort is a setback the user planned, not comfort
        comfort = self._heat_reference()
        eco = float(room.get("eco_heat", DEFAULT_ECO_HEAT))
        if not self._in_comfort_block(ts) or heat < (comfort + eco) / 2:
            return "not_comfort"
        return None

    def apply(self, targets: TargetTemps, ts: float) -> TargetTemps:
        """*targets* with the offset in force at *ts*."""
        if targets.heat is None:
            return targets
        offset = self._available(ts)
        if offset <= 0.0 or self.suppression(ts, targets.heat) is not None:
            return targets
        heat = round(targets.heat + offset * (1.0 - self._night(ts)), 2)
        cool = targets.cool
        if cool is not None:
            # A gap below the dead band moves along: the planner would split it around its middle.
            # This can raise the cooling target too, by at most the offset; heating is what drives it.
            cool = max(cool, heat + min(cool - targets.heat, SINGLE_POINT_DEADBAND))
        return TargetTemps(heat=heat, cool=cool)

    def wrap(self, resolver: Callable[[float], TargetTemps]) -> Callable[[float], TargetTemps]:
        """The look-ahead resolver with the offset expected at each time."""
        return lambda ts: self.apply(resolver(ts), ts)

    def describe(self, base: TargetTemps, effective: TargetTemps, current_temp: float | None) -> dict[str, Any]:
        """The estimate for the panel, entities and diagnostics."""
        state = self._path[0]
        sky = self._manager.sky
        reason = self.suppression(self._now, base.heat)
        offset = round(effective.heat - base.heat, 2) if effective.heat is not None and base.heat is not None else 0.0
        cause = None
        if state.applied > 0:
            cause = "solar" if state.solar >= state.radiant else "radiant"
        drop = (
            None
            if current_temp is None
            else operative_drop(current_temp, self._manager.outdoor_smoothed, self._surface)
        )

        def rounded(value: float | None, digits: int = 0) -> float | None:
            return None if value is None else round(value, digits)

        return {
            "active": offset > 0,
            "offset": offset,
            "available_offset": state.applied,
            "base_heat_target": base.heat,
            "effective_heat_target": effective.heat,
            "max_offset": self._config.limit,
            "solar_offset": round(state.solar, 2),
            "radiant_offset": round(state.radiant, 2),
            "cause": cause,
            "suppressed_by": reason,
            "confidence": self.confidence,
            "sky_source": sky.source,
            "sky_stale": sky.stale,
            "cloud_coverage": rounded(sky.cloud),
            "clear_sky_irradiance": rounded(self.clear_sky),
            "actual_irradiance": rounded(self.actual),
            "solar_deficit": rounded(self.deficit),
            "exposure_known": bool(self._config.orientations),
            "outdoor_smoothed": rounded(self._manager.outdoor_smoothed, 1),
            "surface_measured": self._surface is not None,
            # An estimate (low air speed, average wall), no measurement and no standard's value
            "operative_estimate": (None if current_temp is None or drop is None else round(current_temp - drop, 1)),
        }


class AdaptiveComfortManager:
    """The weather every room shares, and each room's smoothed offset."""

    def __init__(self, hass: HomeAssistant, weather: WeatherManager) -> None:
        self.hass = hass
        self.weather = weather
        self.sky = SkyReading()
        self.outdoor_smoothed: float | None = None
        self._outdoor_ts: float | None = None
        self._rooms: dict[str, tuple[OffsetState, float]] = {}
        self._sun_cache: dict[float, tuple[float, float, float]] = {}
        self._now = 0.0

    def begin_cycle(self, settings: dict, outdoor: float | None, now: float) -> None:
        """Read the weather once for all rooms; they share *now*, and with it the sun's path."""
        self._now = now
        self._sun_cache = {}
        self.sky = self.weather.read_sky(settings)
        if outdoor is not None:
            self.outdoor_smoothed = smooth_outdoor(self.outdoor_smoothed, self._outdoor_ts, outdoor, now)
            self._outdoor_ts = now

    def _sun_at(self, ts: float) -> tuple[float, float, float]:
        if ts not in self._sun_cache:
            latitude, longitude = self.hass.config.latitude, self.hass.config.longitude
            self._sun_cache[ts] = (
                *solar_position(latitude, longitude, ts),
                estimate_solar_ghi(latitude, longitude, ts),
            )
        return self._sun_cache[ts]

    def sun(self, ts: float) -> tuple[float, float]:
        """Elevation and azimuth in degrees."""
        return self._sun_at(ts)[:2]

    def clear_sky(self, ts: float) -> float:
        """W/m² under a clear sky: the reference, never a reading."""
        return self._sun_at(ts)[2]

    def read_surface(self, room: dict) -> float | None:
        """The room's optional wall surface sensor in °C."""
        entity_id = room.get("adaptive_comfort_surface_sensor") or ""
        state, _ = self.weather.fresh_state(entity_id, SKY_STALE_SECONDS)
        try:
            value = ha_temp_to_celsius(self.hass, float(state.state), entity_id=entity_id) if state else None
        except (TypeError, ValueError):
            return None
        return value if value is not None and -20.0 <= value <= 60.0 else None

    def room(
        self,
        area_id: str,
        room: dict,
        settings: dict,
        *,
        shading: float,
        outdoor: float | None,
        target_reason: str,
        presence_away: bool,
        window_paused: bool,
        mold_prevention: bool,
        in_comfort_block: Callable[[float], bool] | None,
    ) -> RoomComfort | None:
        """This cycle's offset of a room, None when the feature is off for it."""
        if not is_enabled(room, settings):
            self._rooms.pop(area_id, None)
            return None
        blocked: str | None = None
        if not (settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)):
            blocked = "control_off"
        elif room.get("climate_mode") == CLIMATE_MODE_COOL_ONLY:
            blocked = "cool_only"
        elif mold_prevention:
            blocked = "mold_prevention"
        elif room.get("room_hvac_mode") not in (None, "auto", "heat_cool"):
            blocked = "manual_mode"
        elif presence_away:
            blocked = "away"
        elif target_reason not in ("", TARGET_REASON_OVERRIDE, TARGET_REASON_VACATION):
            # shortcut: a reason such as pets_only blocks the whole horizon, also past a known
            # return; the offset comes back one cycle after the people do. Per-time reasons would fix it.
            # Any target not set for a person's comfort; the two named ones end at a known time
            blocked = target_reason
        elif window_paused:
            blocked = "window_open"
        elif outdoor is not None and outdoor > float(settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX)):
            blocked = "mild_weather"
        return RoomComfort(
            self,
            area_id,
            room,
            settings,
            now=self._now,
            shading=shading,
            blocked=blocked,
            in_comfort_block=in_comfort_block,
        )

    def previous(self, area_id: str, now: float) -> tuple[OffsetState, float]:
        """The room's last state and the seconds since; a new room starts from zero and ramps."""
        state, ts = self._rooms.get(area_id, (OffsetState(), now))
        return state, max(0.0, min(MAX_STEP_S, now - ts))

    def remember(self, area_id: str, state: OffsetState, now: float) -> None:
        self._rooms[area_id] = (state, now)

    def remove_room(self, area_id: str) -> None:
        self._rooms.pop(area_id, None)

    # -- Restart --

    def get_state(self) -> dict[str, Any]:
        """What a restart would lose, {} while no room uses the feature."""
        if not self._rooms:
            return {}
        return {
            "outdoor": self.outdoor_smoothed,
            "outdoor_ts": self._outdoor_ts,
            "rooms": {area_id: [*state, ts] for area_id, (state, ts) in self._rooms.items()},
        }

    def load_state(self, saved: Any, now: float) -> None:
        """Take over a recent saved state; anything old or malformed starts from zero."""
        if not isinstance(saved, dict):
            return
        try:
            if saved.get("outdoor") is not None and 0 <= now - float(saved["outdoor_ts"]) <= STATE_MAX_AGE_S:
                self.outdoor_smoothed, self._outdoor_ts = float(saved["outdoor"]), float(saved["outdoor_ts"])
            for area_id, values in (saved.get("rooms") or {}).items():
                solar, radiant, applied, ts = (float(v) for v in values)
                if 0 <= now - ts <= STATE_MAX_AGE_S:
                    self._rooms[area_id] = (OffsetState(solar, radiant, applied), ts)
        except (AttributeError, KeyError, TypeError, ValueError):
            return


def comfort_history_sample(estimate: dict | None) -> dict[str, float | None]:
    """History columns of the estimate; nothing for rooms without the feature."""
    if not estimate:
        return {}
    return {"comfort_offset": estimate["offset"], "cloud_coverage": estimate["cloud_coverage"]}


def adaptive_target_attributes(live: dict | None) -> dict[str, float]:
    """Why an entity's target differs from the user's own; {} while it does not."""
    estimate = (live or {}).get("adaptive_comfort") or {}
    if not estimate.get("active"):
        return {}
    return {"base_heat_target": estimate["base_heat_target"], "adaptive_comfort_offset": estimate["offset"]}
