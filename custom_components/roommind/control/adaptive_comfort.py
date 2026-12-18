"""Adaptive Thermal Comfort: how much warmer a room should be while it misses its usual sun.

Pure functions, no Home Assistant. Every constant below is a conservative heuristic, not a
measured or certified value: the estimate is no PMV/PPD and no standard operative temperature.
The offset only moves the wanted temperature; the thermal model keeps its own solar gain.
"""

from __future__ import annotations

import math
from typing import NamedTuple

from ..utils.mold_utils import estimate_surface_temp
from .solar import surface_irradiance_factor

# K of air temperature per W/m² of missing sun on a fully exposed room: 200 W/m² less outside
# are about 12 W/m² less on a person behind glass, some 1.4 K operative at the window and half
# of it averaged over the room.
SOLAR_K_PER_WM2 = 0.004
# Share of the clear-sky value a measuring sensor may miss without meaning clouds (model error)
MEASURED_TOLERANCE = 0.1
EXPOSURE_DIFFUSE = 0.3  # daylight a room gets whatever way its windows face
EXPOSURE_UNKNOWN = 0.6  # windows of unknown direction

# Radiant proxy: share of outside surfaces around a person, and the *average* outside wall
# (the mould model's f_Rsi is its coldest spot, which says nothing about the whole room)
RADIANT_OUTSIDE_SHARE = 0.35
RADIANT_WALL_FACTOR = 0.9
RADIANT_REFERENCE_OUTDOOR = 10.0  # °C the user's target is assumed to fit as it is

OVERLAP = 0.5  # missing sun and cold walls describe partly the same discomfort

SKY_IRRADIANCE = "irradiance_sensor"
SKY_CLOUD_SENSOR = "cloud_sensor"
SKY_WEATHER = "weather"
SKY_CONDITION = "condition"
SKY_NONE = "none"

CONFIDENCE_FACTOR = {"high": 1.0, "medium": 0.9, "low": 0.5, "none": 0.0}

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


def exposure_list(value: object) -> list[str]:
    """The directions a room's windows face, in compass order; [] for auto.

    Takes the list saved since 1.37.2 and the single direction (or "auto") saved before.
    """
    chosen = {value} if isinstance(value, str) else set(value) if isinstance(value, list | tuple) else set()
    return [name for name in EXPOSURES if name in chosen]


def exposure_factor(elevation: float, azimuth: float, orientations: list[float]) -> float:
    """Share of the outdoor irradiance that matters to a room (0-1) at this sun position."""
    if not orientations:
        return EXPOSURE_UNKNOWN
    direct = sum(surface_irradiance_factor(azimuth, elevation, o) for o in orientations) / len(orientations)
    return EXPOSURE_DIFFUSE + (1.0 - EXPOSURE_DIFFUSE) * direct


def solar_deficit(clear_sky: float, actual: float, *, measured: bool = False) -> float:
    """W/m² missing against a clear sky. Absolute, not a ratio: a ratio would saturate at dawn."""
    reference = clear_sky * (1.0 - MEASURED_TOLERANCE) if measured else clear_sky
    return max(0.0, reference - max(0.0, actual))


def solar_offset(deficit: float, *, exposure: float, shading: float, sensitivity: float, confidence: float) -> float:
    """K wanted for the missing sun. Closed covers: the room would not have seen the sun anyway."""
    return SOLAR_K_PER_WM2 * deficit * exposure * max(0.0, min(1.0, shading)) * sensitivity * confidence


def operative_drop(air: float, outdoor: float | None, surface: float | None = None) -> float | None:
    """K the estimated operative temperature lies below the air temperature (low air speed).

    T_operative = (T_air + T_mrt) / 2, with the outside walls at *surface* (measured) or estimated
    from the smoothed outdoor temperature. None without either.
    """
    if surface is None:
        if outdoor is None:
            return None
        surface = estimate_surface_temp(air, outdoor, RADIANT_WALL_FACTOR)
    return RADIANT_OUTSIDE_SHARE * (air - surface) / 2


def radiant_offset(target: float, outdoor: float | None, surface: float | None, sensitivity: float) -> float:
    """K wanted for walls colder than on a day the target already fits. Never negative."""
    # shortcut: a measured wall replaces the estimate, so a wall that is always cold raises the
    # target on mild days too; compare it with its own mild-day reading if users report that.
    drop = operative_drop(target, outdoor, surface)
    usual = operative_drop(target, min(RADIANT_REFERENCE_OUTDOOR, target))
    if drop is None or usual is None:
        return 0.0
    return max(0.0, drop - usual) * sensitivity


def combine(solar: float, radiant: float, limit: float) -> float:
    """Both parts together, without counting the same discomfort twice."""
    return min(limit, max(solar, radiant) + OVERLAP * min(solar, radiant))


class Stabiliser(NamedTuple):
    """How fast the offset may follow the weather."""

    tau_s: float
    rate_k_per_h: float
    deadband: float


class OffsetState(NamedTuple):
    """Smoothed parts of a room's offset and the offset in force (steps of 0.1 K)."""

    solar: float = 0.0
    radiant: float = 0.0
    applied: float = 0.0


SETTLED = 0.02  # K; an exponential never arrives, and the deadband would hold the last step back


def step(
    state: OffsetState,
    *,
    solar: float,
    radiant: float,
    solar_ceiling: float,
    limit: float,
    dt_s: float,
    tuning: Stabiliser,
) -> OffsetState:
    """One time step towards the wanted parts.

    *solar_ceiling* is the most the present sun could be missed: it takes the solar part to
    zero by sunset, whatever the smoothing still carries.
    """
    share = 1.0 - math.exp(-dt_s / tuning.tau_s)
    most = tuning.rate_k_per_h * dt_s / 3600

    def follow(old: float, wanted: float) -> float:
        if abs(wanted - old) <= SETTLED:
            return wanted
        return old + max(-most, min(most, share * (wanted - old)))

    new_solar = min(follow(state.solar, min(solar, limit)), solar_ceiling)
    new_radiant = follow(state.radiant, min(radiant, limit))
    total = combine(new_solar, new_radiant, limit)
    applied = min(state.applied, limit)
    if total < 0.05:
        applied = 0.0
    elif abs(total - applied) >= tuning.deadband - 1e-9:
        applied = min(round(total, 1), limit)
    return OffsetState(new_solar, new_radiant, applied)
