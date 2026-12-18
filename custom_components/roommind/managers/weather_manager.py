"""Weather forecast manager for RoomMind."""

from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any, NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..control.adaptive_comfort import SKY_CLOUD_SENSOR, SKY_CONDITION, SKY_IRRADIANCE, SKY_NONE, SKY_WEATHER
from ..utils.temp_utils import ha_temp_to_celsius

_LOGGER = logging.getLogger(__name__)

# Weather services refresh every 10-60 min; a reading older than this says nothing about now
SKY_STALE_SECONDS = 2 * 3600
IRRADIANCE_STALE_SECONDS = 3600
FORECAST_ENTRY_MAX_SECONDS = 3 * 3600  # an entry covers the time up to the next one, at most this
MAX_IRRADIANCE = 1500.0  # W/m²
_IRRADIANCE_UNITS = {"W/m²": 1.0, "W/m2": 1.0, "kW/m²": 1000.0, "kW/m2": 1000.0, "BTU/(h⋅ft²)": 3.1546}
# Cloud cover guessed from the condition alone, on the clear side. Missing ones (windy, hail,
# exceptional) say nothing about the sky.
_CONDITION_CLOUDS = {
    "sunny": 0.0,
    "clear-night": 0.0,
    "partlycloudy": 40.0,
    "cloudy": 80.0,
    "fog": 80.0,
    "rainy": 90.0,
    "pouring": 95.0,
    "snowy": 90.0,
    "snowy-rainy": 90.0,
    "lightning": 90.0,
    "lightning-rainy": 95.0,
}


class SkyReading(NamedTuple):
    """The sky now: a measured irradiance (W/m²) or a cloud cover (%), and where it comes from."""

    source: str = SKY_NONE
    irradiance: float | None = None
    cloud: float | None = None
    stale: bool = False  # a configured source was left out because it is too old


class ForecastHour(NamedTuple):
    """One forecast entry, found by its own time."""

    ts: float
    temperature: float | None
    cloud: float | None
    guessed: bool  # cloud cover from the condition, not a number


def _number(raw: Any, low: float, high: float) -> float | None:
    """*raw* as a finite number in range, else None."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if low <= value <= high else None  # NaN fails both comparisons


class WeatherManager:
    """Manages weather forecast retrieval and conversion."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._outdoor_forecast: list[dict] = []
        self._hours_of: list[dict] | None = None
        self._hours: list[ForecastHour] = []

    @property
    def forecast(self) -> list[dict]:
        """Return the current outdoor forecast."""
        return self._outdoor_forecast

    async def async_read_forecast(self, settings: dict) -> list[dict]:
        """Read weather forecast from configured weather entity."""
        weather_entity = settings.get("weather_entity", "")
        if not weather_entity:
            self._outdoor_forecast = []
            return []

        # Calling get_forecasts on a missing/unavailable entity makes HA core
        # log a warning (e.g. during startup before the weather integration
        # has loaded, see #326) — skip until the entity is available.
        entity_state = self.hass.states.get(weather_entity)
        if entity_state is None or entity_state.state in ("unavailable", "unknown"):
            _LOGGER.debug(
                "Weather entity %s not available, skipping forecast read",
                weather_entity,
            )
            self._outdoor_forecast = []
            return []

        # Modern approach: use weather.get_forecasts service (HA 2024.6+)
        try:
            response = await self.hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": weather_entity, "type": "hourly"},
                blocking=True,
                return_response=True,
            )
            entity_data = response.get(weather_entity, {}) if isinstance(response, dict) else {}  # type: ignore[union-attr]
            forecasts = entity_data.get("forecast", []) if isinstance(entity_data, dict) else []
            if isinstance(forecasts, list) and forecasts:
                result = self._convert_forecast_temps(forecasts)  # type: ignore[arg-type]
                self._outdoor_forecast = result
                return result
        except Exception:
            _LOGGER.debug(
                "weather.get_forecasts service call failed for %s, falling back to state attributes",
                weather_entity,
            )

        # Fallback: read deprecated state attribute (older HA versions)
        state = self.hass.states.get(weather_entity)
        if state is None:
            self._outdoor_forecast = []
            return []
        forecast = state.attributes.get("forecast")
        if isinstance(forecast, list):
            result = self._convert_forecast_temps(forecast)
            self._outdoor_forecast = result
            return result
        self._outdoor_forecast = []
        return []

    def _convert_forecast_temps(self, forecasts: list[dict]) -> list[dict]:
        """Convert forecast temperatures from HA units to Celsius."""
        result = []
        for f in forecasts:
            temp = f.get("temperature")
            try:
                temp = float(temp) if isinstance(temp, (int, float)) and not isinstance(temp, bool) else None
            except OverflowError:  # an int beyond the float range
                temp = None
            if temp is not None and math.isfinite(temp):
                result.append({**f, "temperature": ha_temp_to_celsius(self.hass, temp)})
            else:
                # Keep the hour (alignment, clouds); the planner falls back for its temperature
                result.append({k: v for k, v in f.items() if k != "temperature"})
        return result

    def fresh_state(self, entity_id: str, max_age: float) -> tuple[Any, bool]:
        """The entity's usable state (or None), and whether it was dropped for its age."""
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in ("unavailable", "unknown"):
            return None, False
        reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
        if isinstance(reported, datetime) and (dt_util.utcnow() - reported).total_seconds() > max_age:
            return None, True
        return state, False

    def read_sky(self, settings: dict) -> SkyReading:
        """The sky now from the best source: irradiance sensor, cloud sensor, weather entity, condition.

        Unknown stays unknown: it is neither a clear nor a covered sky.
        """
        state, stale = self.fresh_state(
            settings.get("adaptive_comfort_irradiance_sensor") or "", IRRADIANCE_STALE_SECONDS
        )
        if state is not None:
            factor = _IRRADIANCE_UNITS.get(str(state.attributes.get("unit_of_measurement")))
            raw = _number(state.state, 0.0, MAX_IRRADIANCE)
            value = _number(raw * factor, 0.0, MAX_IRRADIANCE) if raw is not None and factor is not None else None
            if value is not None:
                return SkyReading(SKY_IRRADIANCE, irradiance=value)
        state, old = self.fresh_state(settings.get("adaptive_comfort_cloud_sensor") or "", SKY_STALE_SECONDS)
        stale = stale or old
        if state is not None and (cloud := _number(state.state, 0.0, 100.0)) is not None:
            return SkyReading(SKY_CLOUD_SENSOR, cloud=cloud, stale=stale)
        state, old = self.fresh_state(settings.get("weather_entity") or "", SKY_STALE_SECONDS)
        stale = stale or old
        if state is not None:
            cloud = _number(state.attributes.get("cloud_coverage"), 0.0, 100.0)
            if cloud is not None:
                return SkyReading(SKY_WEATHER, cloud=cloud, stale=stale)
            if (cloud := _CONDITION_CLOUDS.get(state.state)) is not None:
                return SkyReading(SKY_CONDITION, cloud=cloud, stale=stale)
        return SkyReading(stale=stale)

    def forecast_hour(self, ts: float) -> ForecastHour | None:
        """The forecast entry that covers *ts*, by its timestamp (never by its place in the list)."""
        if self._hours_of is not self._outdoor_forecast:
            self._hours_of = self._outdoor_forecast
            hours = []
            for entry in self._outdoor_forecast:
                raw = entry.get("datetime")
                when = (
                    raw if isinstance(raw, datetime) else dt_util.parse_datetime(raw) if isinstance(raw, str) else None
                )
                if when is None:
                    continue
                cloud = _number(entry.get("cloud_coverage"), 0.0, 100.0)
                guess = None if cloud is not None else _CONDITION_CLOUDS.get(str(entry.get("condition")))
                hours.append(
                    ForecastHour(
                        dt_util.as_utc(when).timestamp(),
                        entry.get("temperature"),
                        cloud if cloud is not None else guess,
                        guess is not None,
                    )
                )
            self._hours = sorted(hours, key=lambda hour: hour.ts)
        covering = next((hour for hour in reversed(self._hours) if hour.ts <= ts), None)
        return covering if covering is not None and ts - covering.ts < FORECAST_ENTRY_MAX_SECONDS else None

    @staticmethod
    def extract_cloud_series(forecast: list[dict]) -> list[float | None] | None:
        """Extract cloud_coverage values from forecast entries.

        Returns None if no cloud data is available (clear-sky fallback).
        """
        if not forecast:
            return None
        series: list[float | None] = []
        for entry in forecast:
            cc = entry.get("cloud_coverage")
            series.append(float(cc) if cc is not None else None)
        return series if any(v is not None for v in series) else None
