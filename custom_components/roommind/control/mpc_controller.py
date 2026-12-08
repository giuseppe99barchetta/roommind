"""MPC-based climate controller for RoomMind."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.core import HomeAssistant

from ..const import (
    AC_BOOST_DELTA_MAX,
    AC_BOOST_DELTA_MIN,
    AC_COOLING_BOOST_TARGET,
    AC_HEATING_BOOST_TARGET,
    APPROACH_RATE_MIN,
    BANGBANG_COOL_HYSTERESIS,
    BANGBANG_HEAT_HYSTERESIS,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    DEFAULT_COMFORT_WEIGHT,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    HEATING_BOOST_TARGET,
    MIN_POWER_FRACTION,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    PROPORTIONAL_DEADBAND_C,
    PROPORTIONAL_DEADBAND_NEAR_TARGET_C,
    PROPORTIONAL_SETPOINT_DWELL_SECONDS,
    SINGLE_POINT_DEADBAND,
    TargetTemps,
    is_override_active,
    make_roommind_context,
)
from ..managers.room_climate import capped_fan_mode
from ..utils.climate_commands import async_climate_call, is_held
from ..utils.device_utils import (
    DEFAULT_IDLE_SETBACK_OFFSET,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_LOW,
    IDLE_ACTION_OFF,
    IDLE_ACTION_SETBACK,
    get_ac_eids,
    get_direct_setpoint_eids,
    get_idle_action,
    get_trv_eids,
    get_valve_entities,
    has_reliable_hvac_modes,
)
from ..utils.temp_utils import (
    celsius_delta_to_ha,
    celsius_to_ha_temp,
    get_temperature_rounding_mode,
    quantize_temperature_to_step,
)
from .direct_valve import async_release_valve, async_set_valve, clear_valve_cache
from .mpc_optimizer import MPCOptimizer, MPCPlan, preheat_max_blocks
from .residual_heat import get_min_run_blocks, heat_min_run_blocks
from .thermal_model import RoomModelManager

if TYPE_CHECKING:
    from ..managers.heat_source_orchestrator import HeatSourcePlan

_LOGGER = logging.getLogger(__name__)

_SENTINEL: object = object()  # default marker for backward-compat keyword detection
_ACTIVE_HVAC_MODES = frozenset({"heat", "cool", "heat_cool", "auto", "dry"})

# Cache of last successfully sent command per climate entity.
# Fallback for IR devices that don't report temperature attributes.
# Persists across MPCController instances (created fresh each 30s cycle),
# resets on integration reload (module reimport).
_last_commands: dict[str, dict[str, Any]] = {}
_setpoint_override_warned: set[str] = set()
# Resolved (heat, cool) targets at each device's last active command, so the compressor
# hold can tell a deliberate target change from a room that merely reached its target.
_active_targets: dict[str, tuple[float | None, float | None]] = {}
# Devices the hold already throttled to minimum (room past its target): one send per hold.
_hold_modulated: set[str] = set()
# Last proportional setpoint send per device: (monotonic send time, (heat, cool) targets it was
# computed for, the command cache entry it left). Any later command to the device replaces that
# cache entry and so ends the dwell (#317).
_proportional_sent: dict[str, tuple[float, tuple[float | None, float | None], dict[str, Any]]] = {}


def _now() -> float:
    return time.monotonic()


def _carries_setpoint(data: dict) -> bool:
    """A set_temperature payload with a single setpoint or a low/high range."""
    return "temperature" in data or "target_temp_low" in data


# A resolved target that moved by more than this since the last active command is a
# deliberate change (°C)
COMPRESSOR_HOLD_RETARGET_TOLERANCE = 0.05
# Compressor hold: a heating unit keeps its boost until the room is this far above the heating
# target (and at least at the cooling target), the cooling side mirrored. With single-point
# targets (heat == cool) the margin keeps "target reached" from ending the hold.
HOLD_OVERSHOOT_MARGIN = 0.5


def _target_moved(previous: float | None, current: float | None) -> bool:
    if previous is None or current is None:
        return previous is not current
    return abs(previous - current) > COMPRESSOR_HOLD_RETARGET_TOLERANCE


def _cache_entry(service: str, data: dict) -> dict[str, Any]:
    """Build a cache entry from a service call."""
    return {
        "service": service,
        "hvac_mode": data.get("hvac_mode"),
        "temperature": data.get("temperature"),
        "target_temp_low": data.get("target_temp_low"),
        "target_temp_high": data.get("target_temp_high"),
    }


def _should_use_cache(state: Any) -> bool:
    """Return True when the sent-command cache should be trusted.

    The cache exists for IR-controlled devices that never report state changes.
    When a device has a real HVAC state (not unavailable/unknown), the device's
    actual reported state is authoritative and the cache must not suppress
    retries — a cached "off" must not prevent re-sending when the device
    clearly reports it is still heating.
    """
    if state is None:
        return True
    return state.state in ("unavailable", "unknown")


def _snap_to_step(
    value: float,
    step: float | None,
    hass: HomeAssistant | None = None,
) -> float:
    """Snap to a device step while preserving the legacy two-argument API."""
    mode = get_temperature_rounding_mode(hass) if hass is not None else "nearest"
    return quantize_temperature_to_step(value, step, mode)


def clear_command_cache() -> None:
    """Clear the sent-command cache (for tests)."""
    _last_commands.clear()
    _setpoint_override_warned.clear()
    _active_targets.clear()
    _proportional_sent.clear()
    _hold_modulated.clear()
    clear_valve_cache()


def _resolve_idle_setpoint(
    state: Any,
    fallback_setpoint: float | None,
    *,
    area_id: str = "unknown",
    entity_id: str = "unknown",
) -> float | None:
    """Pick the best setpoint to idle a device.

    Returns min_temp when available (authoritative device floor),
    otherwise fallback_setpoint. Returns None if neither works.
    """
    min_temp: float | None = None
    if state:
        raw = state.attributes.get("min_temp")
        if raw is not None:
            try:
                val = float(raw)
            except (ValueError, TypeError):
                val = -1.0
            if val > 0:
                min_temp = val
            elif fallback_setpoint is None:
                _LOGGER.warning(
                    "Area '%s': device '%s' reports min_temp=%s (<= 0), "
                    "no fallback available — cannot lower setpoint (Z2M/firmware bug?)",
                    area_id,
                    entity_id,
                    raw,
                )

    return min_temp if min_temp is not None else fallback_setpoint


_FORCED_CLOSE_SETPOINT_C = 5.0  # Lowest setpoint common TRVs accept


async def _send_idle_setpoint(
    hass: HomeAssistant,
    entity_id: str,
    state: Any,
    setpoint: float,
    *,
    area_id: str = "unknown",
) -> None:
    """Lower a device's temperature setpoint during idle. Best-effort."""
    features = state.attributes.get("supported_features")
    if isinstance(features, int) and not features & ClimateEntityFeature.TARGET_TEMPERATURE:
        return  # e.g. Hisense in fan_only: exposes min_temp but cannot accept a setpoint

    current = state.attributes.get("temperature")
    if current is not None and round(float(current), 1) == round(setpoint, 1):
        _setpoint_override_warned.discard(entity_id)
        return

    dev_min = state.attributes.get("min_temp")
    dev_max = state.attributes.get("max_temp")
    if dev_min is not None:
        try:
            dev_min_f = float(dev_min)
            if setpoint < dev_min_f:
                setpoint = dev_min_f
        except (ValueError, TypeError):
            pass
    if dev_max is not None:
        try:
            dev_max_f = float(dev_max)
            if setpoint > dev_max_f:
                setpoint = dev_max_f
        except (ValueError, TypeError):
            pass
    if current is not None and round(float(current), 1) == round(setpoint, 1):
        return

    cached = _last_commands.get(entity_id)
    if (
        cached
        and cached.get("service") == "set_temperature"
        and cached.get("temperature") is not None
        and round(cached["temperature"], 1) == round(setpoint, 1)
        and current is not None
    ):
        if entity_id not in _setpoint_override_warned:
            _LOGGER.warning(
                "Area '%s': device '%s' setpoint is %.1f but RoomMind previously sent %.1f — "
                "an external controller may be overriding the setpoint. "
                "Check the device's own schedule/minimum temperature settings",
                area_id,
                entity_id,
                float(current),
                setpoint,
            )
            _setpoint_override_warned.add(entity_id)

    try:
        if await async_climate_call(
            hass,
            "set_temperature",
            {"entity_id": entity_id, "temperature": setpoint},
            blocking=True,
            context=make_roommind_context(),
        ):
            _last_commands[entity_id] = _cache_entry("set_temperature", {"temperature": setpoint})
    except Exception:
        _LOGGER.warning(
            "Area '%s': climate.set_temperature(%.1f) failed on '%s'",
            area_id,
            setpoint,
            entity_id,
            exc_info=True,
        )


async def async_turn_off_climate(
    hass: HomeAssistant,
    entity_id: str,
    *,
    area_id: str = "unknown",
    fallback_setpoint: float | None = None,
) -> None:
    """Turn off a climate entity, falling back to min_temp for heat-only devices.

    Some TRVs (e.g. Shelly) only support hvac_modes: ["heat"] with no "off".
    For these devices, setting the temperature to min_temp effectively closes
    the valve.  For cooling-only devices without "off", max_temp is used.
    """
    state = hass.states.get(entity_id)
    hvac_modes: list[str] = (state.attributes.get("hvac_modes") or []) if state else []

    # Normal path: "off" is supported (or modes unknown → assume supported)
    if not hvac_modes or "off" in hvac_modes:
        # Permanently-off devices (e.g. Wavin Sentio): hvac_modes only contains
        # "off", meaning there is no real mode transition.  Heating is controlled
        # purely via the temperature setpoint.  Sending set_hvac_mode("off") to
        # these devices can reset the setpoint, undoing the lowering.  Only lower
        # the setpoint for these devices, never send set_hvac_mode.
        permanently_off = bool(hvac_modes) and set(hvac_modes) == {"off"}

        effective_setpoint = _resolve_idle_setpoint(
            state,
            fallback_setpoint,
            area_id=area_id,
            entity_id=entity_id,
        )

        if state and state.state == "off":
            if permanently_off and effective_setpoint is not None:
                await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
            return  # already off

        if permanently_off:
            if state and effective_setpoint is not None:
                await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
            return

        # Cache fallback for IR devices (only when device has no reliable state)
        if _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_hvac_mode" and cached.get("hvac_mode") == "off":
                return
        # Defense-in-depth for heating-only devices (e.g. Wavin AHC9000):
        # some valves ignore OFF but accept a low setpoint while heating.
        # Never send the minimum setpoint to an AC/heat pump that can cool:
        # it is not an OFF command and can activate unwanted cooling.
        cooling_capable = any(mode in hvac_modes for mode in ("cool", "heat_cool", "dry", "fan_only"))
        if state and effective_setpoint is not None and not cooling_capable:
            await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)

        try:
            if await async_climate_call(
                hass,
                "set_hvac_mode",
                {"entity_id": entity_id, "hvac_mode": "off"},
                blocking=True,
                context=make_roommind_context(),
            ):
                _last_commands[entity_id] = _cache_entry("set_hvac_mode", {"hvac_mode": "off"})
        except Exception:
            _LOGGER.warning(
                "Area '%s': climate.set_hvac_mode(off) failed on '%s'",
                area_id,
                entity_id,
                exc_info=True,
            )
        return

    # Fallback: device does not support "off" → set to min_temp / max_temp
    assert state is not None  # guaranteed: hvac_modes non-empty implies state exists
    is_cooling = "cool" in hvac_modes or "heat_cool" in hvac_modes
    fallback_temp = state.attributes.get("max_temp") if is_cooling else state.attributes.get("min_temp")

    if fallback_temp is None:
        _LOGGER.warning(
            "Area '%s': device '%s' has no 'off' mode and no %s attribute, cannot turn off reliably",
            area_id,
            entity_id,
            "max_temp" if is_cooling else "min_temp",
        )
        return

    # Same guard as defense-in-depth path above: max_temp <= 0 for cooling devices
    # is equally implausible and indicates a Z2M/firmware bug.
    if float(fallback_temp) <= 0:
        _LOGGER.warning(
            "Area '%s': device '%s' reports %s=%s (<= 0), cannot use as fallback setpoint (Z2M/firmware bug?)",
            area_id,
            entity_id,
            "max_temp" if is_cooling else "min_temp",
            fallback_temp,
        )
        return

    # Redundancy: skip if already at fallback temp
    is_range = state.attributes.get("target_temp_low") is not None
    if is_range:
        cur_check = (
            state.attributes.get("target_temp_low") if not is_cooling else state.attributes.get("target_temp_high")
        )
        if cur_check is not None and round(cur_check, 1) == round(fallback_temp, 1):
            return
        if cur_check is None and _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_temperature":
                c_low = cached.get("target_temp_low")
                c_high = cached.get("target_temp_high")
                if (
                    c_low is not None
                    and c_high is not None
                    and round(c_low, 1) == round(fallback_temp, 1)
                    and round(c_high, 1) == round(fallback_temp, 1)
                ):
                    return
        svc_data: dict = {"entity_id": entity_id, "target_temp_low": fallback_temp, "target_temp_high": fallback_temp}
    else:
        current_temp_setting = state.attributes.get("temperature")
        if current_temp_setting is not None and round(current_temp_setting, 1) == round(fallback_temp, 1):
            return
        if current_temp_setting is None and _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if (
                cached
                and cached.get("service") == "set_temperature"
                and cached.get("temperature") is not None
                and round(cached["temperature"], 1) == round(fallback_temp, 1)
            ):
                return
        svc_data = {"entity_id": entity_id, "temperature": fallback_temp}

    _LOGGER.debug(
        "Area '%s': device '%s' has no 'off' mode, setting temperature to %s as fallback",
        area_id,
        entity_id,
        fallback_temp,
    )
    try:
        if await async_climate_call(
            hass,
            "set_temperature",
            svc_data,
            blocking=True,
            context=make_roommind_context(),
        ):
            _last_commands[entity_id] = _cache_entry("set_temperature", svc_data)
    except Exception:
        _LOGGER.warning(
            "Area '%s': climate.set_temperature(%s) fallback failed on '%s'",
            area_id,
            fallback_temp,
            entity_id,
            exc_info=True,
        )


async def async_idle_device(
    hass: HomeAssistant,
    entity_id: str,
    devices: list[dict],
    *,
    area_id: str = "unknown",
    targets: TargetTemps | None = None,
    force_off: bool = False,
    window_open: bool = False,
    preserve_fan_only: bool = False,
    fan_only_conditions_met: bool = True,
    head_offset: float = 0.0,
) -> None:
    """Idle a climate device per its configured idle_action.

    ``head_offset``: learned offset of an AC's own sensor while idle (K), added to a setback
    so the unit restarts at the same room temperature (0 unless enabled, #461).

    "off"      -> async_turn_off_climate() (existing behavior)
    "fan_only" -> hvac_mode=fan_only + set_fan_mode(idle_fan_mode)
    "setback"  -> keep current hvac_mode, shift target by offset
    "low"      -> lower setpoint to device min_temp, never send set_hvac_mode(off)
    Falls back to off when the configured action is not applicable.

    ``force_off`` marks an explicit user request to shut the room down
    (schedule_off_action / presence_away_action = "off").  It outranks the
    per-device idle_action, which only expresses "no heat/cool demand right
    now" — e.g. fan_only would keep an AC circulating air after the schedule
    ended (#368).  IDLE_ACTION_LOW is exempt: it exists because some battery
    Zigbee TRVs enter deep sleep in hvac_mode=off and lose later wake-up
    commands (#183), and lowering to min_temp already stops all heat output.
    """
    idle_action, idle_fan_mode = get_idle_action(devices, entity_id)
    smart_fan_mode = next(
        (
            str(device["_roommind_smart_ventilation"])
            for device in devices
            if device.get("entity_id") == entity_id and device.get("_roommind_smart_ventilation")
        ),
        "",
    )
    if smart_fan_mode and not force_off:
        idle_action, idle_fan_mode = IDLE_ACTION_FAN_ONLY, smart_fan_mode
    if force_off and idle_action != IDLE_ACTION_LOW:
        idle_action = IDLE_ACTION_OFF
    # A setback setpoint still heats/cools into an open window.
    if window_open and idle_action == IDLE_ACTION_SETBACK:
        idle_action = IDLE_ACTION_OFF
    elif idle_action == IDLE_ACTION_FAN_ONLY and not fan_only_conditions_met:
        idle_action = IDLE_ACTION_OFF

    if preserve_fan_only:
        state = hass.states.get(entity_id)
        if state and state.state == "fan_only":
            _LOGGER.debug(
                "Area '%s': preserving manual fan_only on '%s' while idling",
                area_id,
                entity_id,
            )
            return

    # Fallback low setpoint (in HA display units) for devices where min_temp
    # is not effective (e.g. Wavin Sentio with min_temp=0 or high min_temp).
    fallback_temp: float | None = None
    if targets is not None and targets.heat is not None:
        fallback_temp = celsius_to_ha_temp(hass, targets.heat - DEFAULT_IDLE_SETBACK_OFFSET)

    # --- LOW branch ---
    # Some TRVs (e.g. battery Zigbee valves) enter deep-sleep hibernation after
    # extended time in hvac_mode=off, causing later wake-up commands to be lost.
    # "low" keeps the device out of off-mode by only lowering the setpoint.
    if idle_action == IDLE_ACTION_LOW:
        state = hass.states.get(entity_id)
        if state is None:
            return
        if fallback_temp is None and force_off:
            # A forced closure with no target still closes the valve: a frost-level setpoint
            fallback_temp = celsius_to_ha_temp(hass, _FORCED_CLOSE_SETPOINT_C)
        effective_setpoint = _resolve_idle_setpoint(
            state,
            fallback_temp,
            area_id=area_id,
            entity_id=entity_id,
        )
        if effective_setpoint is not None:
            await _send_idle_setpoint(hass, entity_id, state, effective_setpoint, area_id=area_id)
        return

    # --- SETBACK branch ---
    if idle_action == IDLE_ACTION_SETBACK:
        state = hass.states.get(entity_id)
        current_hvac = state.state if state else None

        if current_hvac not in ("heat", "cool") or targets is None:
            _LOGGER.debug(
                "Area '%s': setback not applicable for '%s' (hvac=%s, targets=%s), falling back to off",
                area_id,
                entity_id,
                current_hvac,
                targets,
            )
            await async_turn_off_climate(hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp)
            return

        # Compute setback temperature
        if current_hvac == "heat" and targets.heat is not None:
            setback_temp = targets.heat - DEFAULT_IDLE_SETBACK_OFFSET
        elif current_hvac == "cool" and targets.cool is not None:
            setback_temp = targets.cool + DEFAULT_IDLE_SETBACK_OFFSET
        else:
            await async_turn_off_climate(hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp)
            return

        setback_temp += head_offset
        # Convert to HA units FIRST, then clamp to device min/max
        # (device attributes min_temp/max_temp are in HA units, not Celsius)
        ha_t = celsius_to_ha_temp(hass, setback_temp)
        min_t = state.attributes.get("min_temp")
        max_t = state.attributes.get("max_temp")
        if min_t is not None:
            ha_t = max(ha_t, float(min_t))
        if max_t is not None:
            ha_t = min(ha_t, float(max_t))
        step = state.attributes.get("target_temp_step")
        if step is not None:
            ha_t = _snap_to_step(ha_t, float(step), hass)
            if min_t is not None:
                ha_t = max(ha_t, float(min_t))
            if max_t is not None:
                ha_t = min(ha_t, float(max_t))

        # Redundancy check: already at setback temp
        current_temp_attr = state.attributes.get("temperature")
        if current_temp_attr is not None and abs(float(current_temp_attr) - ha_t) < 0.1:
            return

        # Cache check (only for devices without reliable state feedback)
        if _should_use_cache(state):
            cached = _last_commands.get(entity_id)
            if cached and cached.get("service") == "set_temperature" and cached.get("temperature") == ha_t:
                return

        _LOGGER.debug(
            "Area '%s': setback on '%s' — target %.1f → %.1f",
            area_id,
            entity_id,
            targets.heat if current_hvac == "heat" else targets.cool,
            ha_t,
        )
        try:
            if await async_climate_call(
                hass,
                "set_temperature",
                {"entity_id": entity_id, "temperature": ha_t},
                blocking=True,
                context=make_roommind_context(),
            ):
                _last_commands[entity_id] = _cache_entry("set_temperature", {"temperature": ha_t})
        except Exception:
            _LOGGER.warning(
                "Area '%s': climate.set_temperature(%.1f) failed on '%s'",
                area_id,
                ha_t,
                entity_id,
                exc_info=True,
            )
        return

    # --- OFF branch ---
    if idle_action != IDLE_ACTION_FAN_ONLY:
        await async_turn_off_climate(hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp)
        return

    state = hass.states.get(entity_id)
    hvac_modes: list[str] = (state.attributes.get("hvac_modes") or []) if state else []

    if "fan_only" not in hvac_modes:
        _LOGGER.warning(
            "Area '%s': device '%s' configured for fan_only idle but does not support it, falling back to off",
            area_id,
            entity_id,
        )
        await async_turn_off_climate(hass, entity_id, area_id=area_id, fallback_setpoint=fallback_temp)
        return

    if idle_fan_mode and state is not None:
        # Under the device's noise ceiling, as everywhere RoomMind re-sends a stored speed
        device: dict = next((d for d in devices if d.get("entity_id") == entity_id), {})
        idle_fan_mode = (
            capped_fan_mode(
                list(state.attributes.get("fan_modes") or []),
                idle_fan_mode,
                device.get("max_fan_mode"),
                state.attributes.get("fan_mode"),
            )
            or ""
        )

    # Redundancy check: already in fan_only with correct (or unsettable) fan_mode
    if state and state.state == "fan_only":
        current_fan = state.attributes.get("fan_mode")
        fan_modes_supported = state.attributes.get("fan_modes") or []
        if not idle_fan_mode or current_fan == idle_fan_mode or idle_fan_mode not in fan_modes_supported:
            return

    # Cache fallback for IR devices (only when device has no reliable state)
    if _should_use_cache(state):
        cached = _last_commands.get(entity_id)
        if cached and cached.get("service") == "set_hvac_mode" and cached.get("hvac_mode") == "fan_only":
            if not idle_fan_mode:
                return

    try:
        if await async_climate_call(
            hass,
            "set_hvac_mode",
            {"entity_id": entity_id, "hvac_mode": "fan_only"},
            blocking=True,
            context=make_roommind_context(),
        ):
            _last_commands[entity_id] = _cache_entry("set_hvac_mode", {"hvac_mode": "fan_only"})
    except Exception:
        _LOGGER.warning(
            "Area '%s': climate.set_hvac_mode(fan_only) failed on '%s'",
            area_id,
            entity_id,
            exc_info=True,
        )
        return

    if idle_fan_mode:
        fan_modes: list[str] = (state.attributes.get("fan_modes") or []) if state else []
        if idle_fan_mode in fan_modes:
            try:
                await async_climate_call(
                    hass,
                    "set_fan_mode",
                    {"entity_id": entity_id, "fan_mode": idle_fan_mode},
                    blocking=True,
                    context=make_roommind_context(),
                )
            except Exception:
                _LOGGER.warning(
                    "Area '%s': climate.set_fan_mode('%s') failed on '%s'",
                    area_id,
                    idle_fan_mode,
                    entity_id,
                    exc_info=True,
                )
        else:
            _LOGGER.debug(
                "Area '%s': device '%s' does not support fan_mode '%s' (available: %s)",
                area_id,
                entity_id,
                idle_fan_mode,
                fan_modes,
            )


def _with_deadband(heat: float, cool: float) -> tuple[float, float]:
    """Widen a heat/cool pair narrower than SINGLE_POINT_DEADBAND around its middle."""
    if cool - heat >= SINGLE_POINT_DEADBAND:
        return heat, cool
    middle = (heat + cool) / 2
    half = SINGLE_POINT_DEADBAND / 2
    return middle - half, middle + half


def resolve_hvac_mode(desired: str, hvac_modes: list[str]) -> str | None:
    """Pick the best available hvac_mode for the desired intent.

    Fallback: heat/cool/heat_cool -> "auto" if desired mode unavailable.
    Returns None if no compatible mode exists.
    """
    if not hvac_modes or desired in hvac_modes:
        return desired
    if desired in ("heat", "cool", "heat_cool") and "auto" in hvac_modes:
        return "auto"
    return None


# Assumed full mode set for devices whose hvac_modes attribute is unreliable.
# Deliberately excludes "heat_cool" so the cascade falls through to separate
# "heat"/"cool" branches which work for more device types.
_ASSUMED_FULL_MODES: list[str] = ["off", "heat", "cool", "fan_only"]


def _effective_ac_modes(state: Any) -> list[str]:
    """Return hvac_modes, assuming full capability when modes appear unreliable.

    When a device reports no active modes (heat/cool/heat_cool/auto),
    the integration likely hides modes or is misconfigured.  Return a
    generous assumed set so the command cascade picks the right mode.  The actual
    service call may still fail — the caller's try/except handles that safely.
    """
    if state is None:
        return []
    modes = state.attributes.get("hvac_modes") or []
    if has_reliable_hvac_modes(state):
        return modes
    return _ASSUMED_FULL_MODES


# Maximum prediction uncertainty (degC) for MPC to be used.
# Physical meaning: "use MPC when the 5-min prediction is accurate to ±0.5°C."
MPC_MAX_PREDICTION_STD = 0.5

# Planning parameters
PLAN_DT_MINUTES = 5
MIN_HORIZON_HOURS = 2
# 24 h: the optimizer runs synchronously in the event loop.
MAX_HORIZON_BLOCKS = 24 * 60 // PLAN_DT_MINUTES
HORIZON_MULTIPLIER = 2.5
DEFAULT_OUTDOOR_TEMP_FALLBACK = 10.0
SAFETY_GUARD_MIN_BLOCKS = 6  # Minimum guard horizon (30 min floor)
GUARD_PREDICTION_MARGIN = 0.2  # °C margin for prediction-based guard bypass
HARD_OVERSHOOT_CEILING = 1.0  # °C — model-independent max overshoot before forced idle
# A fast system only starts once the room is this far past the target: the optimizer
# alone switched at the target itself, every other cycle. One sensor step for TRVs and
# for cooling; an AC heating the air node sees it drop back 0.2-0.3 K right after a
# stop, so heating that an AC takes part in (also TRV + heat pump rooms, orchestrated
# or not) uses the bang-bang hysteresis. Cooling with 0.2 K let a sunny room sit above
# the cool target almost three times as long for ~7 % fewer starts (sim ekf-summer-ac).
MPC_START_HYSTERESIS = 0.1
_TEMP_EPSILON = 1e-6  # sensor floats like 20.899999999999 still read 20.9

# Minimum sample counts before MPC is allowed.
# Each EKF update covers ~3 min (EKF_UPDATE_MIN_DT), so these correspond
# to real-time requirements of ~3 h idle + ~1 h active-mode data.
MIN_IDLE_UPDATES = 60  # ~3 h of idle data at 3-min EKF intervals
MIN_ACTIVE_UPDATES = 20  # ~1 h of heating or cooling data


def check_acs_can_heat(hass: HomeAssistant, room_config: dict) -> bool:
    """Check if any AC entity in the room supports heating."""
    for eid in get_ac_eids(room_config.get("devices", [])):
        state = hass.states.get(eid)
        if state is None:
            continue
        modes = _effective_ac_modes(state)
        if "heat" in modes or "heat_cool" in modes or "auto" in modes:
            return True
    return False


def get_can_heat_cool(
    room_config: dict,
    outdoor_temp: float | None = None,
    outdoor_cooling_min: float = DEFAULT_OUTDOOR_COOLING_MIN,
    outdoor_heating_max: float = DEFAULT_OUTDOOR_HEATING_MAX,
    acs_can_heat: bool = False,
    *,
    override_active: bool = False,
) -> tuple[bool, bool]:
    """Determine whether heating/cooling are allowed for a room.

    Accounts for climate_mode, device availability, and outdoor temperature
    gating.  This is the single source of truth — used by coordinator,
    controller, and analytics.

    When *acs_can_heat* is True, ACs that support heating (heat pumps)
    contribute to the heating capability of the room.

    When *override_active* is True, outdoor temperature gating is bypassed
    because the user has explicitly requested a specific target temperature.
    """
    climate_mode = room_config.get("climate_mode", "auto")
    can_heat = climate_mode != CLIMATE_MODE_COOL_ONLY and (
        bool(get_trv_eids(room_config.get("devices", []))) or acs_can_heat
    )
    can_cool = climate_mode != CLIMATE_MODE_HEAT_ONLY and bool(get_ac_eids(room_config.get("devices", [])))

    if outdoor_temp is not None and not override_active:
        # Per-direction rescue set by the coordinator when the room is far
        # from its target (see OUTDOOR_GATE_RESCUE_DELTA).
        rescue = room_config.get("_outdoor_gate_rescue") or {}
        if outdoor_temp > outdoor_heating_max and not rescue.get("heat"):
            can_heat = False
        if outdoor_temp < outdoor_cooling_min and not rescue.get("cool"):
            can_cool = False

    return can_heat, can_cool


def fill_missing_targets(heat: float | None, cool: float | None, fallback: float) -> tuple[float, float]:
    """Give the optimizer a numeric (heat, cool) pair for a possibly one-sided target.

    ``None`` means "no demand on that side". With both sides missing the room is
    held where it is (``fallback``). A missing heat target must not be filled with
    a room temperature above the cool target: the optimizer raises the cool target
    to at least the heat target, so a cooling-only override (``heat=None``) would
    otherwise be lifted to the current room temperature and never cool (#388).
    """
    if cool is None:
        return (fallback, fallback) if heat is None else (heat, fallback)
    if heat is None:
        return min(fallback, cool), cool
    return heat, cool


def is_mpc_active(
    model_manager: RoomModelManager,
    area_id: str,
    can_heat: bool,
    can_cool: bool,
    current_temp: float,
    outdoor_temp: float,
    *,
    room_sides: tuple[bool, bool] | None = None,
) -> bool:
    """Check if MPC control is active for a room.

    Single source of truth for MPC activation — used by coordinator
    and analytics. ``room_sides`` = (can_heat, can_cool) without the outdoor
    limits: when those limits close both sides, the sample gates judge the sides
    the room has. Without it a cool-only room in winter that never cooled read
    as ready (only the idle gate was left).
    """
    model = model_manager.get_model(area_id)
    Q_check = model.Q_heat if can_heat else (-model.Q_cool if can_cool else 0.0)
    pred_std = model_manager.get_prediction_std(area_id, Q_check, current_temp, outdoor_temp, PLAN_DT_MINUTES)
    if pred_std >= MPC_MAX_PREDICTION_STD:
        return False

    if not can_heat and not can_cool and room_sides is not None:
        can_heat, can_cool = room_sides
    n_idle, n_heating, n_cooling = model_manager.get_mode_counts(area_id)
    if n_idle < MIN_IDLE_UPDATES:
        return False
    if can_heat and n_heating < MIN_ACTIVE_UPDATES:
        return False
    if can_cool and n_cooling < MIN_ACTIVE_UPDATES:
        return False
    return True


def ac_boost_delta(settings: dict) -> float:
    """Max °C an AC setpoint may sit beyond the room target (comfort slider)."""
    cw: float = settings.get("comfort_weight", DEFAULT_COMFORT_WEIGHT)
    return min(
        AC_BOOST_DELTA_MAX,
        AC_BOOST_DELTA_MIN + (AC_BOOST_DELTA_MAX - AC_BOOST_DELTA_MIN) * cw / DEFAULT_COMFORT_WEIGHT,
    )


class MPCController:
    """MPC-based climate controller for a single room.

    Falls back to bang-bang with hysteresis when model confidence is low.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        room_config: dict,
        *,
        model_manager: RoomModelManager,
        outdoor_temp: float | None = None,
        outdoor_forecast: list[dict] | None = None,
        settings: dict | None = None,
        previous_mode: str = MODE_IDLE,
        has_external_sensor: bool = True,
        target_resolver: Callable[[float], TargetTemps | float] | None = None,
        q_solar: float = 0.0,
        latitude: float = 0.0,
        longitude: float = 0.0,
        cloud_series: list[float | None] | None = None,
        q_residual: float = 0.0,
        heating_system_type: str = "",
        mode_on_since: float | None = None,
        shading_factor: float = 1.0,
        q_occupancy: float = 0.0,
        head_offsets: Callable[[str, str], float] | None = None,
        afterglow: dict[str, Any] | None = None,
    ) -> None:
        self.hass = hass
        # Learned radiator afterglow in control (room switch, #493): {"scale", "tau", "heat_run",
        # "planning_temp"}; None (switch off) plans exactly as before
        self._afterglow = afterglow
        # Learned AC head offsets (#461), None while the setting is off
        self._head_offsets = head_offsets
        self.room_config = room_config
        self.thermostats: list[str] = get_trv_eids(room_config.get("devices", []))
        self.acs: list[str] = get_ac_eids(room_config.get("devices", []))
        self._devices: list[dict] = room_config.get("devices", [])
        self._direct_eids: set[str] = get_direct_setpoint_eids(self._devices)
        # Direct valve control (#413): opt-in per TRV, needs RoomMind's own room sensor
        self._valve_entities = get_valve_entities(self._devices)
        self.climate_mode: str = room_config.get("climate_mode", "auto")
        self.outdoor_temp = outdoor_temp
        self.outdoor_forecast = outdoor_forecast or []
        self.previous_mode = previous_mode
        self.has_external_sensor = has_external_sensor
        self._model_manager = model_manager
        self._area_id = room_config.get("area_id", "unknown")
        self._target_resolver = target_resolver
        self.last_plan: MPCPlan | None = None
        self.q_solar = q_solar
        self._latitude = latitude
        self._longitude = longitude
        self._cloud_series = cloud_series or []
        self.q_residual = q_residual
        self._heating_system_type = heating_system_type
        self._mode_on_since = mode_on_since
        self._shading_factor = shading_factor
        self.q_occupancy = q_occupancy
        self._idle_targets: TargetTemps | None = None
        # Strictest heat / cool target within the MPC guard window (set by _evaluate_mpc): what a
        # pre-heat or pre-cool works towards, for heat-source orchestration
        self._lead_heat: float | None = None
        self._lead_cool: float | None = None
        # Devices confirmed commanded into an active mode by the last async_apply
        # (failed service calls and deliberate idles are excluded).
        self.commanded_on: set[str] = set()
        self._force_off = False
        self._window_open = False
        self._fan_only_presence_home = True
        self._fan_only_schedule_active = True

        s = settings or {}
        self.outdoor_cooling_min = s.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN)
        self.outdoor_heating_max = s.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX)

        # Comfort weight from UI slider (0-100, default 70 = comfort-biased).
        # Maps to optimizer w_comfort / w_energy ratio.
        cw = s.get("comfort_weight", 70)
        self._w_comfort = max(1.0, cw / 10.0)
        self._w_energy = max(1.0, (100 - cw) / 10.0)
        # How far ahead the pre-heat deadline may start a run (the Priority slider)
        self._preheat_max_blocks = preheat_max_blocks(cw, PLAN_DT_MINUTES)
        self._approach_rate = min(1.0, APPROACH_RATE_MIN + (1.0 - APPROACH_RATE_MIN) * cw / DEFAULT_COMFORT_WEIGHT)
        self._ac_boost_delta = ac_boost_delta(s)

    def _fan_only_conditions_met(self, entity_id: str) -> bool:
        """Return whether the configured fan-only filters permit this device."""
        if self._window_open and not self.room_config.get("keep_fan_only_on_window_open", True):
            return False
        device: dict = next((d for d in self._devices if d.get("entity_id") == entity_id), {})
        if device.get("idle_action") != IDLE_ACTION_FAN_ONLY:
            return True
        if device.get("fan_only_require_presence", False) and not self._fan_only_presence_home:
            return False
        if device.get("fan_only_require_schedule", False) and not self._fan_only_schedule_active:
            return False
        if device.get("fan_only_only_after_cooling", False):
            state = self.hass.states.get(entity_id)
            if state is None or state.state not in ("cool", "fan_only"):
                return False
        seasons = device.get("fan_only_seasons", [])
        if not seasons:
            return True
        season = self.hass.states.get("sensor.season")
        return season is not None and season.state in seasons

    async def async_evaluate(
        self,
        current_temp: float | None,
        targets: TargetTemps | float | None = None,
        *,
        target_temp: float | None | object = _SENTINEL,
    ) -> tuple[str, float]:
        """Evaluate what action to take. Returns (mode, power_fraction).

        Accepts TargetTemps for dual heat/cool targets or a single float
        for backward compatibility. ``target_temp`` keyword kept for callers
        that haven't migrated yet.
        """
        # Backward compat: accept legacy keyword
        if target_temp is not _SENTINEL:
            targets = target_temp  # type: ignore[assignment]

        # Backward compat: single float → TargetTemps(heat=val, cool=val)
        if not isinstance(targets, TargetTemps):
            t = targets
            targets = TargetTemps(heat=t, cool=t) if t is not None else TargetTemps(heat=None, cool=None)

        # A single-point target (schedule block "temperature") must not make a
        # room that can both heat and cool switch direction around one value.
        can_heat_now, can_cool_now = self._get_can_heat_cool()
        if can_heat_now and can_cool_now and targets.heat is not None and targets.cool is not None:
            heat, cool = _with_deadband(targets.heat, targets.cool)
            targets = TargetTemps(heat=heat, cool=cool)

        if not self.has_external_sensor:
            mode = self._evaluate_managed_mode(targets)
            return mode, 1.0  # managed mode: device self-regulates

        # Use the model's prediction uncertainty to decide MPC vs bang-bang.
        # Compute std for the actual operating conditions (heating power as proxy).
        model = self._model_manager.get_model(self._area_id)
        can_heat, can_cool = self._get_can_heat_cool()
        Q_check = model.Q_heat if can_heat else (-model.Q_cool if can_cool else 0.0)
        T_out = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
        pred_std = self._model_manager.get_prediction_std(
            self._area_id,
            Q_check,
            current_temp or 20.0,
            T_out,
            PLAN_DT_MINUTES,
            q_solar=self.q_solar,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
        )
        if pred_std < MPC_MAX_PREDICTION_STD and self._has_enough_data(can_heat, can_cool):
            return self._evaluate_mpc(current_temp, targets)
        # Bang-bang fallback: binary control (1.0 power) for fast EKF learning
        mode = self._evaluate_bangbang(current_temp, targets)
        return mode, 1.0 if mode != MODE_IDLE else 0.0

    def _has_enough_data(self, can_heat: bool, can_cool: bool) -> bool:
        """Check if the model has enough samples for reliable MPC."""
        n_idle, n_heating, n_cooling = self._model_manager.get_mode_counts(self._area_id)
        if n_idle < MIN_IDLE_UPDATES:
            return False
        # Require active-mode data for the modes this room can actually use
        if can_heat and n_heating < MIN_ACTIVE_UPDATES:
            return False
        if can_cool and n_cooling < MIN_ACTIVE_UPDATES:
            return False
        return True

    def _within_min_run(self, mode: str) -> bool:
        """Return True if the given mode is currently active and within its minimum run window.

        Used to prevent premature shutdown of slow heating systems (e.g. underfloor)
        that need a guaranteed minimum run time before being allowed to idle.
        """
        if self.previous_mode != mode or self._mode_on_since is None:
            return False
        # Cooling always runs on an AC; the UFH profile of a hybrid room is not its run time.
        system = self._heating_system_type if mode == MODE_HEATING else ""
        blocks = self._heat_min_run_blocks() if mode == MODE_HEATING else get_min_run_blocks(system, PLAN_DT_MINUTES)
        min_run_seconds = blocks * PLAN_DT_MINUTES * 60
        return (time.time() - self._mode_on_since) < min_run_seconds

    def _predict_idle_drift(self, current_temp: float, dt_minutes: float) -> float:
        """Predict room temperature assuming no active HVAC over *dt_minutes*.

        Used by the safety guard to check whether temperature will drift below
        (or above) target before suppressing optimizer recommendations.
        """
        model = self._model_manager.get_model(self._area_id)
        T_out = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
        return model.predict(
            current_temp,
            T_out,
            Q_active=0.0,
            dt_minutes=dt_minutes,
            q_solar=self.q_solar * self._shading_factor,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
        )

    def _evaluate_mpc(
        self,
        current_temp: float | None,
        targets: TargetTemps,
    ) -> tuple[str, float]:
        """MPC evaluation — use optimizer to determine action and power fraction."""
        if current_temp is None or (targets.heat is None and targets.cool is None):
            return MODE_IDLE, 0.0

        # The rate of the source about to heat, once the room knows it apart (P1)
        model = self._model_manager.get_control_model(self._area_id)
        can_heat, can_cool = self._get_can_heat_cool()

        # Use heat target for horizon computation (heating is most common)
        horizon_target = targets.heat if targets.heat is not None else targets.cool
        horizon_blocks = self._compute_horizon_blocks(model, current_temp, horizon_target)

        # Build outdoor series from forecast or current temp
        outdoor_series = self._build_outdoor_series(horizon_blocks)

        # Build solar series from forecast cloud coverage
        solar_series = self._build_solar_series(horizon_blocks)

        # Build residual heat series (decaying from current q_residual)
        residual_series = self._build_residual_series(horizon_blocks)

        # Build occupancy heat series (constant over horizon)
        occupancy_series = [self.q_occupancy] * horizon_blocks

        # Build dual target series with schedule lookahead for pre-heating/pre-cooling.
        # None values (from "off" action) are replaced with current_temp so the
        # optimizer sees "no deviation needed = idle optimal".
        if self._target_resolver is not None:
            now = time.time()
            dt_seconds = PLAN_DT_MINUTES * 60
            raw_targets = [self._target_resolver(now + i * dt_seconds) for i in range(horizon_blocks)]
            # Extract separate heat and cool series from TargetTemps
            if raw_targets and isinstance(raw_targets[0], TargetTemps):
                filled = [
                    fill_missing_targets(t.heat, t.cool, current_temp) for t in cast(list[TargetTemps], raw_targets)
                ]
                heat_target_series = [h for h, _ in filled]
                cool_target_series = [c for _, c in filled]
            else:
                # Legacy resolver returning float|None
                float_targets = cast(list[float | None], raw_targets)
                heat_target_series = [t if t is not None else current_temp for t in float_targets]
                cool_target_series = list(heat_target_series)
        else:
            fallback_h, fallback_c = fill_missing_targets(targets.heat, targets.cool, current_temp)
            heat_target_series = [fallback_h] * horizon_blocks
            cool_target_series = [fallback_c] * horizon_blocks
        if can_heat and can_cool:
            for i, (h, c) in enumerate(zip(heat_target_series, cool_target_series, strict=True)):
                heat_target_series[i], cool_target_series[i] = _with_deadband(h, c)

        min_run = self._heat_min_run_blocks()

        # Without an outdoor reading or forecast the horizon is DEFAULT_OUTDOOR_TEMP_FALLBACK,
        # a placeholder below the cooling minimum. Gating on it would bar the room from
        # cooling until a reading comes back; _get_can_heat_cool() does not gate then either (#464).
        outdoor_known = self.outdoor_temp is not None or bool(self.outdoor_forecast)

        optimizer = MPCOptimizer(
            model=model,
            can_heat=can_heat,
            can_cool=can_cool,
            w_comfort=self._w_comfort,
            w_energy=self._w_energy,
            outdoor_cooling_min=self.outdoor_cooling_min if outdoor_known else float("-inf"),
            outdoor_heating_max=self.outdoor_heating_max if outdoor_known else float("inf"),
            min_run_blocks=min_run,
            override_active=is_override_active(self.room_config),
            gate_rescue=self.room_config.get("_outdoor_gate_rescue") or {},
            heating_system_type=self._heating_system_type,
            approach_rate=self._approach_rate,
            preheat_max_blocks=self._preheat_max_blocks,
            afterglow_control=self._afterglow is not None,
            heat_capable_ac=self._afterglow is not None and check_acs_can_heat(self.hass, self.room_config),
            residual_scale=self._afterglow["scale"] if self._afterglow else 1.0,
            residual_tau=self._afterglow["tau"] if self._afterglow else None,
        )

        # The plan (only) starts from where a lagging sensor hides the afterglow (#493)
        plan_from = current_temp
        if self._afterglow and self._afterglow.get("planning_temp") is not None:
            plan_from = self._afterglow["planning_temp"]
        plan = optimizer.optimize(
            T_room=plan_from,
            T_outdoor_series=outdoor_series,
            heat_target_series=heat_target_series,
            cool_target_series=cool_target_series,
            dt_minutes=PLAN_DT_MINUTES,
            solar_series=solar_series,
            residual_series=residual_series,
            occupancy_series=occupancy_series,
            initial_mode=self.previous_mode,
            heat_run=self._afterglow.get("heat_run") if self._afterglow else None,
        )
        self.last_plan = plan

        action = plan.get_current_action()
        power_fraction = plan.get_current_power_fraction()

        # Safety guard: don't heat above the maximum upcoming target,
        # don't cool below the minimum upcoming target, while preserving
        # pre-heating/pre-cooling when the model predicts a drift past target.
        # The guard horizon scales with heating system response time and
        # matches the optimizer's per-system lookahead (read from the plan) so
        # mild-weather UFH pre-heat decisions don't get suppressed by a short
        # drift check.
        guard_blocks = max(SAFETY_GUARD_MIN_BLOCKS, min_run, plan.lookahead_blocks, plan.preheat_blocks + 1)
        self._lead_heat = max(heat_target_series[:guard_blocks]) if heat_target_series else None
        self._lead_cool = min(cool_target_series[:guard_blocks]) if cool_target_series else None
        # Only a slow heating system (UFH) needs to start before the room drifts
        # past the target; cooling always runs on an AC.
        slow_heat = min_run > get_min_run_blocks("", PLAN_DT_MINUTES)
        guard_horizon_minutes = guard_blocks * PLAN_DT_MINUTES
        near_heat = heat_target_series[:guard_blocks]
        near_cool = cool_target_series[:guard_blocks]

        # Hard ceiling: force idle when significantly past target, regardless
        # of model predictions or min-run window.  Prevents runaway
        # heating/cooling from a miscalibrated thermal model (#152).
        if near_heat and action == MODE_HEATING and current_temp > max(near_heat) + HARD_OVERSHOOT_CEILING:
            _LOGGER.info(
                "Hard ceiling: suppressing HEATING for %s at %.1f°C (target max %.1f°C + %.1f°C ceiling)",
                self._area_id,
                current_temp,
                max(near_heat),
                HARD_OVERSHOOT_CEILING,
            )
            action = MODE_IDLE
            power_fraction = 0.0
        elif near_cool and action == MODE_COOLING and current_temp < min(near_cool) - HARD_OVERSHOOT_CEILING:
            _LOGGER.info(
                "Hard ceiling: suppressing COOLING for %s at %.1f°C (target min %.1f°C - %.1f°C ceiling)",
                self._area_id,
                current_temp,
                min(near_cool),
                HARD_OVERSHOOT_CEILING,
            )
            action = MODE_IDLE
            power_fraction = 0.0

        # Model-based guard: suppress when model predicts temp stays past
        # target, but allow pre-heating when a drift is predicted. Only a slow
        # heating system may start early: a fast one catches the drift once it
        # happens, and an AC's fast air node makes the 1-node model predict steep
        # drifts that would restart it right after every stop.
        elif near_heat and action == MODE_HEATING and current_temp >= max(near_heat):
            predicted = self._predict_idle_drift(current_temp, guard_horizon_minutes)
            if slow_heat and predicted < min(near_heat) - GUARD_PREDICTION_MARGIN:
                pass  # model predicts dip — allow optimizer's HEAT decision
            elif not self._within_min_run(MODE_HEATING):
                action = MODE_IDLE
                power_fraction = 0.0
        elif near_cool and action == MODE_COOLING and current_temp <= min(near_cool):
            if not self._within_min_run(MODE_COOLING):
                action = MODE_IDLE
                power_fraction = 0.0

        action, power_fraction = self._apply_switching_hysteresis(
            action,
            power_fraction,
            current_temp,
            heat_target_series,
            cool_target_series,
            guard_blocks,
            optimizer,
            outdoor_series[0],
            can_heat=can_heat,
            can_cool=can_cool,
            slow_heat=slow_heat,
        )

        return action, power_fraction

    def _apply_switching_hysteresis(
        self,
        action: str,
        power_fraction: float,
        current_temp: float,
        heat_target_series: list[float],
        cool_target_series: list[float],
        guard_blocks: int,
        optimizer: MPCOptimizer,
        outdoor_temp: float,
        *,
        can_heat: bool,
        can_cool: bool,
        slow_heat: bool,
    ) -> tuple[str, float]:
        """Keep a fast system from toggling heat/idle every cycle around the target.

        The optimizer has no memory: it started the moment the room read below the
        target and stopped the moment it read above, so a sensor resolution step (or
        an AC's air node relaxing right after a stop) switched the device every
        30 s cycle. Two rules:

        * a run only starts past the start hysteresis, unless a stricter target
          is coming up (pre-heating/pre-cooling stays the optimizer's call),
        * a run the optimizer wants to end stays on until its minimum run time is
          over, at gentle power.

        A slow heating system (UFH) keeps the optimizer's heating decisions as they
        are. The hard ceiling still ends a run at once (it set IDLE above, and the
        room is then beyond ``target + ceiling``, where nothing here re-enables it).
        """
        heat_now = heat_target_series[0]
        cool_now = cool_target_series[0]
        heat_rising = max(heat_target_series[:guard_blocks]) > heat_now
        cool_falling = min(cool_target_series[:guard_blocks]) < cool_now

        if action == MODE_HEATING:
            if not slow_heat and self.previous_mode != MODE_HEATING and not heat_rising:
                ac_heats = check_acs_can_heat(self.hass, self.room_config)
                hysteresis = BANGBANG_HEAT_HYSTERESIS if ac_heats or not self.thermostats else MPC_START_HYSTERESIS
                if current_temp > heat_now - hysteresis - _TEMP_EPSILON:
                    return MODE_IDLE, 0.0
        elif action == MODE_COOLING:
            if self.previous_mode != MODE_COOLING and not cool_falling:
                if current_temp < cool_now + MPC_START_HYSTERESIS + _TEMP_EPSILON:
                    return MODE_IDLE, 0.0
        elif (
            not slow_heat
            and self.previous_mode == MODE_HEATING
            and can_heat
            and current_temp < max(heat_target_series[:guard_blocks]) + HARD_OVERSHOOT_CEILING
            and self._within_min_run(MODE_HEATING)
        ):
            return MODE_HEATING, self._gentle_power(optimizer, MODE_HEATING, current_temp, outdoor_temp, heat_now)
        elif (
            self.previous_mode == MODE_COOLING
            and can_cool
            and current_temp > min(cool_target_series[:guard_blocks]) - HARD_OVERSHOOT_CEILING
            and self._within_min_run(MODE_COOLING)
        ):
            return MODE_COOLING, self._gentle_power(optimizer, MODE_COOLING, current_temp, outdoor_temp, cool_now)
        return action, power_fraction

    def _gentle_power(
        self, optimizer: MPCOptimizer, mode: str, current_temp: float, outdoor_temp: float, target: float
    ) -> float:
        """Closed-form power for *mode*, at least MIN_POWER_FRACTION."""
        pf, pf_mode = optimizer.compute_optimal_power(
            current_temp,
            outdoor_temp,
            target,
            PLAN_DT_MINUTES,
            q_solar=self.q_solar * self._shading_factor,
            q_residual=self.q_residual,
            q_occupancy=self.q_occupancy,
        )
        return max(pf, MIN_POWER_FRACTION) if pf_mode == mode else MIN_POWER_FRACTION

    async def _async_hold_retarget(
        self, eid: str, targets: TargetTemps, current_temp: float | None, *, modulating: bool = False
    ) -> None:
        """Pass a deliberately changed target on to a device held by the compressor min-run.

        The hold sends nothing while the resolved target is the one of the last
        active command: the room has only reached it and the unit keeps running on
        its last setpoint (#436). A target that moved since then (eco override,
        vacation, schedule off with eco, presence) would otherwise reach the unit
        only after the min-run. Only the side the device regulates on counts, so
        editing the cooling target does not drop a heating unit. The device stays
        in its mode; one that is off, or has no state, is left alone.

        A room that has run past the far side of its band (heating unit, room at or
        above the cooling target) is handled as before the hold: the target goes
        out and the unit stops heating, so the boost cannot flip it to cooling.
        This applies to units in plain ``heat`` or ``cool`` only. "Past" means
        beyond the far target and at least ``HOLD_OVERSHOOT_MARGIN`` from the near
        one, so a single-point target (heat == cool) does not end the hold the
        moment the room reaches it.
        """
        state = self.hass.states.get(eid)
        hvac = state.state if state else None
        if state is None or hvac not in ("heat", "cool", "heat_cool", "auto"):
            return
        previous = _active_targets.get(eid)
        heat_moved = previous is not None and hvac != "cool" and _target_moved(previous[0], targets.heat)
        cool_moved = previous is not None and hvac != "heat" and _target_moved(previous[1], targets.cool)
        # Past the far side of the band the boost would carry the room over it and
        # flip the unit to the other mode right after the min-run. Only a room that
        # can switch sides cares; heat-only rooms never cool. A heat_cool/auto unit
        # picks its side itself and is left to the rule below.
        heat_overshoot = False
        if hvac == "heat" and self.climate_mode != CLIMATE_MODE_HEAT_ONLY and targets.cool is not None:
            limit = targets.cool if targets.heat is None else max(targets.cool, targets.heat + HOLD_OVERSHOOT_MARGIN)
            heat_overshoot = current_temp is not None and current_temp >= limit
        cool_overshoot = False
        if hvac == "cool" and self.climate_mode != CLIMATE_MODE_COOL_ONLY and targets.heat is not None:
            limit = targets.heat if targets.cool is None else min(targets.heat, targets.cool - HOLD_OVERSHOOT_MARGIN)
            cool_overshoot = current_temp is not None and current_temp <= limit
        if not (heat_moved or cool_moved or heat_overshoot or cool_overshoot):
            await self._async_hold_modulate(eid, state, targets, current_temp, at_once=modulating)
            return
        # Recorded only once the device took the value: a failed or not yet sendable
        # retarget stays pending and is tried again next cycle.
        delivered = False

        if hvac in ("heat", "cool"):
            target = targets.heat if hvac == "heat" else targets.cool
            if target is not None:
                # The unit regulates on its own sensor: a changed target is shifted like any other
                # setpoint (#461). Not an overshoot stop: the plain target must make the unit stop.
                if not (heat_overshoot or cool_overshoot):
                    target += self._head_shift(eid, hvac)
                delivered = await self._call(
                    "set_temperature",
                    {"entity_id": eid, "temperature": celsius_to_ha_temp(self.hass, target)},
                    temp_intent=hvac,
                )
        else:
            # heat_cool/auto regulate from both sides onto what they get, so a single
            # side's value would make the device chase it the wrong way (heating target
            # 17 °C under an eco override cools a 21 °C room, #284).
            heat_ha = celsius_to_ha_temp(self.hass, targets.heat) if targets.heat is not None else None
            cool_ha = celsius_to_ha_temp(self.hass, targets.cool) if targets.cool is not None else None
            if state.attributes.get("target_temp_low") is not None:
                try:
                    low = heat_ha if heat_ha is not None else float(state.attributes["min_temp"])
                    high = cool_ha if cool_ha is not None else float(state.attributes["max_temp"])
                except (KeyError, TypeError, ValueError):
                    return
                delivered = await self._call(
                    "set_temperature",
                    {"entity_id": eid, "target_temp_low": min(low, high), "target_temp_high": max(low, high)},
                )
            elif current_temp is not None:
                # Single setpoint: only a side the room is already past is safe to send.
                if targets.heat is not None and current_temp <= targets.heat and heat_ha is not None:
                    delivered = await self._call(
                        "set_temperature", {"entity_id": eid, "temperature": heat_ha}, temp_intent="heat"
                    )
                elif targets.cool is not None and current_temp >= targets.cool and cool_ha is not None:
                    delivered = await self._call(
                        "set_temperature", {"entity_id": eid, "temperature": cool_ha}, temp_intent="cool"
                    )
        if delivered:
            _active_targets[eid] = (targets.heat, targets.cool)
            # The plain target is below any throttle level: no throttle on top of it this hold
            _hold_modulated.add(eid)

    async def _async_hold_modulate(
        self, eid: str, state: Any, targets: TargetTemps, current_temp: float | None, *, at_once: bool = False
    ) -> None:
        """Throttle a held unit to minimum once the room is ``HOLD_OVERSHOOT_MARGIN`` past its target.

        The hold keeps the last active setpoint so the unit does not stop (#436). Within
        the min run nothing else ends the boost, so a strong unit carried the room past
        the target, in a wide auto band up to the far side. The unit gets the value its
        own sensor reads, rounded up (heating) or down (cooling) to its step: an inverter
        there modulates to minimum and keeps running, where the plain room target would
        stop a unit whose sensor reads warm. Never past the room target, only ever
        lowering (raising for cooling) the held value, and once per hold, so the setpoint
        does not follow the room up and down. Unlike upstream (c56cb2d9) this also applies
        in auto rooms (fork decision: the band rule alone let a held AC heat up to the
        cooling target). *at_once*: do not wait for the margin (an AC that runs on near its target).
        """
        hvac = state.state
        if current_temp is None or eid in _hold_modulated or hvac not in ("heat", "cool"):
            return
        heating = hvac == "heat"
        target = targets.heat if heating else targets.cool
        if target is None:
            return
        past = (
            current_temp >= target + HOLD_OVERSHOOT_MARGIN
            if heating
            else current_temp <= target - HOLD_OVERSHOOT_MARGIN
        )
        if not past and not at_once:
            return
        attrs = state.attributes
        held = attrs.get("temperature")
        if held is None:
            cached = _last_commands.get(eid)
            held = cached.get("temperature") if cached and cached.get("service") == "set_temperature" else None
        reading = attrs.get("current_temperature")
        try:
            held_f = float(held) if held is not None else None
            reading_f = float(reading) if reading is not None else celsius_to_ha_temp(self.hass, current_temp)
        except (TypeError, ValueError):
            return
        if held_f is None:
            return
        raw_step = attrs.get("target_temp_step")
        try:
            step = float(raw_step) if raw_step else (1.0 if eid in self.acs else 0.5)
        except (TypeError, ValueError):
            step = 1.0 if eid in self.acs else 0.5
        bound = celsius_to_ha_temp(self.hass, target)
        tolerance = celsius_delta_to_ha(self.hass, COMPRESSOR_HOLD_RETARGET_TOLERANCE)
        if heating:
            level = max(bound, math.ceil(reading_f / step - 1e-6) * step)
            if level >= held_f - tolerance:
                return
        else:
            level = min(bound, math.floor(reading_f / step + 1e-6) * step)
            if level <= held_f + tolerance:
                return
        _LOGGER.debug(
            "Area '%s': throttling held '%s' from %s to %s (room %.1f, target %.1f)",
            self._area_id,
            eid,
            held_f,
            level,
            current_temp,
            target,
        )
        if await self._call("set_temperature", {"entity_id": eid, "temperature": round(level, 2)}, temp_intent=hvac):
            _hold_modulated.add(eid)

    def _head_shift(self, eid: str, intent: str) -> float:
        """Learned offset of an AC's own sensor for *intent* (K); 0 unless enabled, proportional, Full Control."""
        if self._head_offsets is None or not self.has_external_sensor or eid not in self.acs:
            return 0.0
        if eid in self._direct_eids:
            return 0.0
        return self._head_offsets(eid, intent)

    async def _idle_device(self, hass: HomeAssistant, entity_id: str, devices: list[dict], **kwargs: Any) -> None:
        """``async_idle_device`` with the AC's learned idle head offset for a setback."""
        await async_idle_device(hass, entity_id, devices, head_offset=self._head_shift(entity_id, "idle"), **kwargs)

    def direct_target(self, mode: str, target: float) -> float:
        """Room target a heating/cooling run works towards while *mode* is active.

        While MPC heats ahead of a stricter upcoming target, heat-source orchestration must
        pick its sources against that target, else a pre-heat above the eco target parked
        them all and nothing ran until the block began. Pre-cooling mirrored. Outside MPC
        there is no lead and the target is returned as is.
        """
        if mode == MODE_HEATING and self._lead_heat is not None:
            return max(target, self._lead_heat)
        if mode == MODE_COOLING and self._lead_cool is not None:
            return min(target, self._lead_cool)
        return target

    def _evaluate_bangbang(
        self,
        current_temp: float | None,
        targets: TargetTemps,
    ) -> str:
        """Fallback: bang-bang with hysteresis and dead-band support."""
        if current_temp is None:
            return MODE_IDLE

        can_heat, can_cool = self._get_can_heat_cool()
        heat_target = targets.heat
        cool_target = targets.cool

        # Mode stickiness. While the model learns (bang-bang runs only then), the min run
        # keeps a run going past the target only up to the hard ceiling: a strong AC in a
        # small room otherwise ran its min run at full boost and overheated by 4-8 K. Power
        # stays binary (an AC does not deliver a throttled fraction). Slow heating systems
        # keep the plain rule (UFH: shorter learning runs left the screed idle for hours).
        slow_heat = get_min_run_blocks(self._heating_system_type, PLAN_DT_MINUTES) > get_min_run_blocks(
            "", PLAN_DT_MINUTES
        )
        ceiling = math.inf if slow_heat else HARD_OVERSHOOT_CEILING
        if self.previous_mode == MODE_HEATING and can_heat and heat_target is not None:
            if current_temp < heat_target or (
                self._within_min_run(MODE_HEATING) and current_temp < heat_target + ceiling
            ):
                return MODE_HEATING
            return MODE_IDLE

        if self.previous_mode == MODE_COOLING and can_cool and cool_target is not None:
            if current_temp > cool_target or (
                self._within_min_run(MODE_COOLING) and current_temp > cool_target - ceiling
            ):
                return MODE_COOLING
            return MODE_IDLE

        # From idle: threshold to start
        if can_heat and heat_target is not None and current_temp < heat_target - BANGBANG_HEAT_HYSTERESIS:
            return MODE_HEATING

        if can_cool and cool_target is not None and current_temp > cool_target + BANGBANG_COOL_HYSTERESIS:
            return MODE_COOLING

        return MODE_IDLE

    def _evaluate_managed_mode(self, targets: TargetTemps) -> str:
        """Managed Mode: device self-regulates.

        In auto mode with both thermostats and ACs, both device types
        are activated (each with its own target temp) and self-regulate
        independently.  async_apply handles this via has_external_sensor.
        The returned mode is used for display and outdoor gating only.
        """
        if targets.heat is None and targets.cool is None:
            return MODE_IDLE

        can_heat, can_cool = self._get_can_heat_cool()

        if self.climate_mode == CLIMATE_MODE_COOL_ONLY:
            return MODE_COOLING if can_cool else MODE_IDLE

        if self.climate_mode == CLIMATE_MODE_HEAT_ONLY:
            return MODE_HEATING if can_heat else MODE_IDLE

        # Auto mode: activate all available, non-gated device types.
        # Both thermostats and ACs get their respective target temps and self-regulate.
        if can_heat and can_cool:
            # Both available — display mode based on season heuristic
            return MODE_HEATING
        if can_heat:
            return MODE_HEATING
        if can_cool:
            return MODE_COOLING
        return MODE_IDLE

    def _get_can_heat_cool(self) -> tuple[bool, bool]:
        """Determine whether heating/cooling are allowed based on climate mode."""
        _override = is_override_active(self.room_config)
        can_heat, can_cool = get_can_heat_cool(
            self.room_config,
            self.outdoor_temp,
            self.outdoor_cooling_min,
            self.outdoor_heating_max,
            acs_can_heat=check_acs_can_heat(self.hass, self.room_config),
            override_active=_override,
        )

        if self.outdoor_temp is not None:
            if _override and (
                self.outdoor_temp < self.outdoor_cooling_min or self.outdoor_temp > self.outdoor_heating_max
            ):
                _LOGGER.debug(
                    "%s: override active, outdoor gate bypassed (outdoor=%.1f, cooling_min=%.1f, heating_max=%.1f)",
                    self._area_id,
                    self.outdoor_temp,
                    self.outdoor_cooling_min,
                    self.outdoor_heating_max,
                )
            elif not _override:
                if self.outdoor_temp < self.outdoor_cooling_min:
                    _LOGGER.debug(
                        "%s: outdoor gate blocking cooling (outdoor=%.1f < cooling_min=%.1f)",
                        self._area_id,
                        self.outdoor_temp,
                        self.outdoor_cooling_min,
                    )
                if self.outdoor_temp > self.outdoor_heating_max:
                    _LOGGER.debug(
                        "%s: outdoor gate blocking heating (outdoor=%.1f > heating_max=%.1f)",
                        self._area_id,
                        self.outdoor_temp,
                        self.outdoor_heating_max,
                    )

        return can_heat, can_cool

    def _compute_horizon_blocks(self, model: Any, current_temp: float, target_temp: float | None) -> int:
        """Compute adaptive horizon in blocks.

        target_temp can be a single value or the primary target from TargetTemps.
        """
        if target_temp is None:
            return int(MIN_HORIZON_HOURS * 60 / PLAN_DT_MINUTES)
        delta = abs(current_temp - target_temp) + 3.0  # extra margin
        # The slower direction sets the horizon: a heat-only room keeps the untrained default
        # cooling rate, and taking the faster one cut a slow room's pre-heat window to 2 h.
        rates = [q for q in (model.Q_heat, model.Q_cool) if q > 0]
        if rates:
            rate = min(rates) / (model.C * 60)  # °C/min approx
            if rate > 0:
                est_minutes = delta / rate
                horizon_minutes = max(MIN_HORIZON_HOURS * 60, est_minutes * HORIZON_MULTIPLIER)
                return min(MAX_HORIZON_BLOCKS, max(24, int(horizon_minutes / PLAN_DT_MINUTES)))
        return int(MIN_HORIZON_HOURS * 60 / PLAN_DT_MINUTES)  # default 24 blocks = 2h

    def _build_outdoor_series(self, n_blocks: int) -> list[float]:
        """Build outdoor temperature series for the MPC horizon.

        Block 0 uses the real-time outdoor sensor reading (most accurate for
        "now"). Subsequent blocks expand each hourly forecast entry to
        ``60 // PLAN_DT_MINUTES`` blocks. The series is padded with the last
        forecast value when the horizon exceeds the available forecast length.
        """
        if not self.outdoor_forecast:
            T = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK
            return [T] * n_blocks

        blocks_per_hour = 60 // PLAN_DT_MINUTES
        fallback = self.outdoor_temp if self.outdoor_temp is not None else DEFAULT_OUTDOOR_TEMP_FALLBACK

        series: list[float] = []
        for f in self.outdoor_forecast:
            temp = f.get("temperature")
            if temp is None:
                temp = fallback
            series.extend([temp] * blocks_per_hour)
            if len(series) >= n_blocks:
                break

        if self.outdoor_temp is not None:
            series[0] = self.outdoor_temp

        while len(series) < n_blocks:
            series.append(series[-1])

        return series[:n_blocks]

    def _build_solar_series(self, n_blocks: int) -> list[float]:
        """Build solar irradiance series for MPC horizon from forecast cloud data."""
        from .solar import build_solar_series

        # Expand hourly cloud coverage to 5-min blocks (×12 per hour)
        cloud_per_block: list[float | None] | None = None
        if self._cloud_series:
            expanded: list[float | None] = []
            for cc in self._cloud_series:
                expanded.extend([cc] * 12)
            cloud_per_block = expanded[:n_blocks]
            while len(cloud_per_block) < n_blocks:
                cloud_per_block.append(cloud_per_block[-1] if cloud_per_block else None)

        series = build_solar_series(
            self._latitude,
            self._longitude,
            n_blocks,
            dt_minutes=PLAN_DT_MINUTES,
            cloud_series=cloud_per_block,
        )
        # MPC uses unshaded solar to avoid oscillation feedback loop:
        # covers deployed → low solar prediction → retract → high solar → deploy
        return series

    @property
    def predicted_peak_temp(self) -> float | None:
        """Return the maximum predicted temperature over the MPC lookahead horizon.

        Available after async_evaluate() has been called.
        Returns None if no MPC plan was computed (bang-bang mode or insufficient data).
        """
        plan = self.last_plan
        if plan is None or not plan.temperatures or len(plan.temperatures) < 2:
            return None
        return max(plan.temperatures[1:])  # Skip index 0 (current T)

    def _heat_min_run_blocks(self) -> int:
        """Heating min run: the profile's, a single block for a radiator storing a lot of heat (#493)."""
        if not self._afterglow:
            return get_min_run_blocks(self._heating_system_type, PLAN_DT_MINUTES)
        return heat_min_run_blocks(
            self._heating_system_type,
            PLAN_DT_MINUTES,
            q_heat=self._model_manager.get_control_model(self._area_id).residual_rate,
            scale=self._afterglow["scale"],
            tau_minutes=self._afterglow["tau"],
            fast_heater=check_acs_can_heat(self.hass, self.room_config),
        )

    def _build_residual_series(self, n_blocks: int) -> list[float] | None:
        """Build decaying residual heat series for MPC horizon."""
        if self.q_residual <= 0 or not self._heating_system_type:
            return None
        from ..const import HEATING_SYSTEM_PROFILES, RESIDUAL_HEAT_CUTOFF

        profile = HEATING_SYSTEM_PROFILES.get(self._heating_system_type)
        if not profile:
            return None
        tau = profile["tau_minutes"]
        if self._afterglow and self._afterglow.get("tau") is not None:
            tau = self._afterglow["tau"]  # learned decay (afterglow control)
        if tau <= 0:
            return None
        series: list[float] = []
        for i in range(n_blocks):
            q = self.q_residual * math.exp(-i * PLAN_DT_MINUTES / tau)
            series.append(q if q >= RESIDUAL_HEAT_CUTOFF else 0.0)
        return series

    async def async_apply(self, mode: str, *args: Any, valve_floor_pct: float = 0.0, **kwargs: Any) -> None:
        """Apply the determined mode (``_async_apply_modes``), then the TRVs' valve openings.

        ``valve_floor_pct``: the least opening of a heating valve (the boiler's minimum while it delivers).
        """
        await self._async_apply_modes(mode, *args, **kwargs)
        if self._valve_entities:
            power_fraction = kwargs.get("power_fraction", args[1] if len(args) > 1 else 1.0)
            exclude = kwargs.get("exclude_eids", args[3] if len(args) > 3 else None) or set()
            await self._async_sync_valves(
                mode, power_fraction, kwargs.get("heat_source_plan"), exclude, valve_floor_pct
            )

    async def _async_sync_valves(
        self,
        mode: str,
        power_fraction: float,
        plan: HeatSourcePlan | None,
        exclude: set[str],
        floor: float = 0.0,
    ) -> None:
        """Pin the valve of each TRV with direct valve control that heats now; hand the others back.

        A TRV heats when this cycle commanded it on in a heating room with RoomMind's own
        sensor: its valve sits at the power the room needs (the plan's for orchestrated
        rooms) instead of the TRV's own regulation against its warm head. Every other TRV
        (idle, cooling, window, Managed Mode, parked) gets its regulation back. Excluded TRVs
        (boiler bypass, valve-protection cycle) belong to their owner and are not touched.
        After the climate commands: the setpoint goes out first, as without valve control.
        ``floor`` raises only a heating valve, never one handed back.
        """
        plan_pf = {c.entity_id: c.power_fraction for c in plan.commands if c.active} if plan else None
        for eid, valve in self._valve_entities.items():
            if eid in exclude:
                continue
            heats = mode == MODE_HEATING and self.has_external_sensor and eid in self.commanded_on
            pf = power_fraction if plan_pf is None else plan_pf.get(eid)
            if heats and pf is not None:
                await async_set_valve(
                    self.hass,
                    eid,
                    valve.opening,
                    valve.closing,
                    max(0.0, min(1.0, pf)) * 100,
                    area_id=self._area_id,
                    target=self._idle_targets.heat if self._idle_targets else None,
                    idle_opening=valve.idle_opening,
                    floor=floor,
                )
            else:
                await async_release_valve(
                    self.hass, eid, valve.opening, valve.closing, area_id=self._area_id, idle_opening=valve.idle_opening
                )

    async def _async_apply_modes(
        self,
        mode: str,
        targets: TargetTemps | float | None = None,
        power_fraction: float = 1.0,
        current_temp: float | None = None,
        exclude_eids: set[str] | None = None,
        *,
        target_temp: float | None | object = _SENTINEL,
        heating_boost_target: float | None = None,
        ac_heating_boost_target: float | None = None,
        cooling_boost_target: float | None = None,
        heat_source_plan: HeatSourcePlan | None = None,
        compressor_forced_on: set[str] | None = None,
        compressor_forced_off: set[str] | None = None,
        modulating_eids: set[str] | None = None,
        force_off: bool = False,
        window_open: bool = False,
        fan_only_presence_home: bool = True,
        fan_only_schedule_active: bool = True,
    ) -> None:
        """Apply the determined mode with proportional valve control.

        ``modulating_eids``: those of ``compressor_forced_on`` that run on near their
        target, so they are throttled at once.

        ``force_off`` signals that the room was shut down on purpose
        (schedule_off_action / presence_away_action = "off") rather than merely
        having no demand, so per-device idle_action must not keep devices
        running (#368).
        """
        _forced_on = compressor_forced_on or set()
        _forced_off = compressor_forced_off or set()
        for eid in self.thermostats + self.acs:
            if eid not in _forced_on:
                _hold_modulated.discard(eid)  # a new hold may throttle again

        # Backward compat: accept legacy keyword
        if target_temp is not _SENTINEL:
            targets = target_temp  # type: ignore[assignment]

        # Backward compat: single float → TargetTemps
        if not isinstance(targets, TargetTemps):
            t = targets
            targets = TargetTemps(heat=t, cool=t) if t is not None else TargetTemps(heat=None, cool=None)

        # Store targets for _call delegation (setback idle_action) — must be
        # after backward-compat conversion so legacy callers get a TargetTemps.
        self._idle_targets = targets
        self.commanded_on = set()
        self._force_off = force_off
        self._window_open = window_open
        self._fan_only_presence_home = fan_only_presence_home
        self._fan_only_schedule_active = fan_only_schedule_active

        # Resolve effective target_temp for the current mode
        if mode == MODE_HEATING:
            target_temp = targets.heat
        elif mode == MODE_COOLING:
            target_temp = targets.cool
        else:
            target_temp = targets.heat if targets.heat is not None else targets.cool

        if mode != MODE_IDLE and target_temp is None:
            mode = MODE_IDLE

        # After the guard above, target_temp is guaranteed non-None for HEATING/COOLING.
        # We assign a typed local for downstream use.
        effective_target: float = target_temp if target_temp is not None else 0.0

        # Dynamic boost: use device-reported limits, fall back to constants
        trv_heat_boost = heating_boost_target if heating_boost_target is not None else HEATING_BOOST_TARGET
        ac_heat_boost = ac_heating_boost_target if ac_heating_boost_target is not None else AC_HEATING_BOOST_TARGET
        ac_cool_boost = cooling_boost_target if cooling_boost_target is not None else AC_COOLING_BOOST_TARGET

        can_heat, can_cool = self._get_can_heat_cool()

        _exclude = set(exclude_eids or set())

        # Auxiliary AC modes are thermally idle but must not receive an
        # intermediate OFF from the normal idle path.  Keep this routing here
        # (rather than monkey-patching MPCController from room_climate.py) so
        # the controller has a single explicit source of truth.
        requested_hvac_mode = self.room_config.get("room_hvac_mode")
        keep_fan_on_window_open = self.room_config.get("keep_fan_only_on_window_open", True)
        auxiliary_allowed = (requested_hvac_mode == "dry" and not window_open) or (
            requested_hvac_mode == "fan_only" and (not window_open or keep_fan_on_window_open)
        )
        if auxiliary_allowed:
            _exclude.update(self.acs)

        thermostats = [e for e in self.thermostats if e not in _exclude]

        # Managed mode (no external sensor) with auto climate mode and
        # both device types: activate each device in its natural mode so
        # both can self-regulate against the target temperature.
        if (
            not self.has_external_sensor
            and self.climate_mode not in (CLIMATE_MODE_HEAT_ONLY, CLIMATE_MODE_COOL_ONLY)
            and mode != MODE_IDLE
        ):
            # In managed auto mode, thermostats get heat target and ACs get cool target
            ha_heat_target = celsius_to_ha_temp(self.hass, targets.heat) if targets.heat is not None else None
            ha_cool_target = celsius_to_ha_temp(self.hass, targets.cool) if targets.cool is not None else None
            for eid in thermostats + self.acs:
                if eid not in _forced_off:
                    _active_targets[eid] = (targets.heat, targets.cool)
            for eid in thermostats:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                if can_heat and ha_heat_target is not None:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_heat_target, "hvac_mode": "heat"},
                        temp_intent="heat",
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
            for eid in [e for e in self.acs if e not in _exclude]:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                ac_state = self.hass.states.get(eid)
                ac_modes = _effective_ac_modes(ac_state)
                ac_target = ha_cool_target if ha_cool_target is not None else ha_heat_target
                ac_heat_target = ha_heat_target if ha_heat_target is not None else ha_cool_target
                if ac_target is None:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
                elif "heat_cool" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat_cool"})
                    # Dual-setpoint: send both targets when device uses range mode
                    ac_state_now = self.hass.states.get(eid)
                    is_range = ac_state_now and ac_state_now.attributes.get("target_temp_low") is not None
                    if is_range and ha_heat_target is not None and ha_cool_target is not None:
                        low = min(ha_heat_target, ha_cool_target)
                        high = max(ha_heat_target, ha_cool_target)
                        await self._call(
                            "set_temperature",
                            {
                                "entity_id": eid,
                                "target_temp_low": low,
                                "target_temp_high": high,
                                "hvac_mode": "heat_cool",
                            },
                        )
                    else:
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ac_target, "hvac_mode": "heat_cool"},
                        )
                elif not thermostats and can_heat and can_cool and "heat" in ac_modes and "cool" in ac_modes:
                    # AC-only room, device supports heat+cool but not heat_cool:
                    # use device's built-in temperature to pick the right mode.
                    dev_temp = ac_state.attributes.get("current_temperature") if ac_state else None
                    if dev_temp is not None and ha_cool_target is not None and dev_temp > ha_cool_target:
                        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ha_cool_target, "hvac_mode": "cool"},
                            temp_intent="cool",
                        )
                    else:
                        ac_heat_t = ha_heat_target if ha_heat_target is not None else ha_cool_target
                        await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": eid, "temperature": ac_heat_t, "hvac_mode": "heat"},
                            temp_intent="heat",
                        )
                elif can_cool and "cool" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ac_target, "hvac_mode": "cool"},
                        temp_intent="cool",
                    )
                elif can_heat and "heat" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ac_heat_target, "hvac_mode": "heat"},
                        temp_intent="heat",
                    )
                elif "auto" in ac_modes:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "auto"})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ac_heat_target, "hvac_mode": "auto"},
                        temp_intent="heat",
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
            return

        if mode == MODE_HEATING and heat_source_plan is not None:
            # Orchestrated heating: route power to specific devices per plan
            # A pre-heat works towards the upcoming target the sources were picked for
            effective_target = self.direct_target(mode, effective_target)
            for cmd in heat_source_plan.commands:
                if cmd.entity_id in _exclude:
                    continue
                if cmd.entity_id in _forced_on and not cmd.active:
                    # Compressor min-run: the plan parked a device that must keep
                    # running. Same rule as the idle hold: the device keeps its last
                    # setpoint unless the target changed on purpose (#436). A device
                    # that reports off (state lag or switched off by hand) is not
                    # switched on again.
                    await self._async_hold_retarget(cmd.entity_id, targets, current_temp)
                    _LOGGER.debug(
                        "Area '%s': keeping '%s' active (compressor min-run protection)",
                        self._area_id,
                        cmd.entity_id,
                    )
                    continue
                if cmd.entity_id in _forced_off and cmd.active:
                    await self._idle_device(
                        self.hass, cmd.entity_id, self._devices, area_id=self._area_id, targets=targets
                    )
                    continue
                if cmd.active:
                    _active_targets[cmd.entity_id] = (targets.heat, targets.cool)
                    if cmd.device_type == "thermostat":
                        if self.has_external_sensor and current_temp is not None:
                            t = round(
                                current_temp + cmd.power_fraction * (trv_heat_boost - current_temp),
                                1,
                            )
                            t = max(effective_target, t)
                            t = min(trv_heat_boost, t)
                        else:
                            t = trv_heat_boost if self.has_external_sensor else effective_target
                        t_final = effective_target if cmd.entity_id in self._direct_eids else t
                        ha_t = celsius_to_ha_temp(self.hass, t_final)
                        await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "heat"})
                        await self._call(
                            "set_temperature",
                            {"entity_id": cmd.entity_id, "temperature": ha_t, "hvac_mode": "heat"},
                            temp_intent="heat",
                            deadband=self._proportional_deadband(cmd.entity_id, current_temp, effective_target),
                        )
                    else:  # ac
                        if self.has_external_sensor and current_temp is not None:
                            t = round(
                                current_temp + cmd.power_fraction * (ac_heat_boost - current_temp),
                                1,
                            )
                            t = max(effective_target, t)
                            t = min(ac_heat_boost, effective_target + self._ac_boost_delta, t)
                            t = min(ac_heat_boost, t + self._head_shift(cmd.entity_id, "heat"))
                        else:
                            t = effective_target
                        t_final = effective_target if cmd.entity_id in self._direct_eids else t
                        ha_t = celsius_to_ha_temp(self.hass, t_final)
                        ac_state = self.hass.states.get(cmd.entity_id)
                        ac_modes = _effective_ac_modes(ac_state)
                        if "heat" in ac_modes:
                            ac_mode = "heat"
                        elif "heat_cool" in ac_modes:
                            ac_mode = "heat_cool"
                        elif "auto" in ac_modes:
                            ac_mode = "auto"
                        else:
                            ac_mode = ""
                        if ac_mode:
                            await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": ac_mode})
                            await self._call(
                                "set_temperature",
                                {"entity_id": cmd.entity_id, "temperature": ha_t, "hvac_mode": ac_mode},
                                temp_intent="heat",
                                deadband=self._proportional_deadband(cmd.entity_id, current_temp, effective_target),
                            )
                        else:
                            await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "off"})
                else:
                    # Inactive device
                    if cmd.device_type == "thermostat":
                        # Idle inactive TRVs via the configured idle_action
                        # (default "off").  Previously the TRV was kept in
                        # heat+setpoint=current_temp, but step snapping
                        # (e.g. 19.3 -> 19.5) could nudge the valve open on
                        # sensor fluctuation, causing a mechanical twitch
                        # and unnecessary heat demand. (#168)
                        await self._idle_device(
                            self.hass,
                            cmd.entity_id,
                            self._devices,
                            area_id=self._area_id,
                            targets=targets,
                        )
                    else:
                        # ACs can be turned off without boiler cycling concerns
                        await self._call("set_hvac_mode", {"entity_id": cmd.entity_id, "hvac_mode": "off"})
            return

        if mode in (MODE_HEATING, MODE_COOLING):
            for eid in thermostats + self.acs:
                if eid not in _forced_off:
                    _active_targets[eid] = (targets.heat, targets.cool)

        if mode == MODE_HEATING:
            # Proportional TRV setpoint for Full Control mode
            if self.has_external_sensor and current_temp is not None:
                trv_target = round(
                    current_temp + power_fraction * (trv_heat_boost - current_temp),
                    1,
                )
                # Floor: never below target (TRV must always aim to heat toward target)
                trv_target = max(effective_target, trv_target)
                # Ceiling: never above boost target
                trv_target = min(trv_heat_boost, trv_target)
            else:
                trv_target = trv_heat_boost if self.has_external_sensor else effective_target
            ha_trv = celsius_to_ha_temp(self.hass, trv_target)
            ha_trv_direct = celsius_to_ha_temp(self.hass, effective_target)
            for eid in thermostats:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                ha_t = ha_trv_direct if eid in self._direct_eids else ha_trv
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
                await self._call(
                    "set_temperature",
                    {"entity_id": eid, "temperature": ha_t, "hvac_mode": "heat"},
                    temp_intent="heat",
                    deadband=self._proportional_deadband(eid, current_temp, effective_target),
                )
            # ACs: proportional setpoint in Full Control, actual target otherwise
            if self.has_external_sensor and current_temp is not None:
                ac_heat_target = round(
                    current_temp + power_fraction * (ac_heat_boost - current_temp),
                    1,
                )
                ac_heat_target = max(effective_target, ac_heat_target)
                ac_heat_target = min(ac_heat_boost, effective_target + self._ac_boost_delta, ac_heat_target)
            else:
                ac_heat_target = effective_target
            ha_ac_target = celsius_to_ha_temp(self.hass, ac_heat_target)
            ha_ac_direct = celsius_to_ha_temp(self.hass, effective_target)
            for eid in [e for e in self.acs if e not in _exclude]:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                ha_t = ha_ac_direct if eid in self._direct_eids else ha_ac_target
                shift = self._head_shift(eid, "heat")
                if shift:
                    ha_t = celsius_to_ha_temp(self.hass, min(ac_heat_boost, ac_heat_target + shift))
                ac_state = self.hass.states.get(eid)
                ac_modes = _effective_ac_modes(ac_state)
                if "heat" in ac_modes:
                    ac_mode = "heat"
                elif "heat_cool" in ac_modes:
                    ac_mode = "heat_cool"
                elif "auto" in ac_modes:
                    ac_mode = "auto"
                else:
                    ac_mode = ""
                if ac_mode:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": ac_mode})
                    await self._call(
                        "set_temperature",
                        {"entity_id": eid, "temperature": ha_t, "hvac_mode": ac_mode},
                        temp_intent="heat",
                        deadband=self._proportional_deadband(eid, current_temp, effective_target),
                    )
                else:
                    await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
        elif mode == MODE_COOLING:
            if self.has_external_sensor and current_temp is not None:
                ac_cool_target = round(
                    current_temp - power_fraction * (current_temp - ac_cool_boost),
                    1,
                )
                ac_cool_target = max(ac_cool_boost, effective_target - self._ac_boost_delta, ac_cool_target)
                ac_cool_target = min(effective_target, ac_cool_target)
            else:
                ac_cool_target = effective_target
            ha_target = celsius_to_ha_temp(self.hass, ac_cool_target)
            ha_cool_direct = celsius_to_ha_temp(self.hass, effective_target)
            for eid in [e for e in self.acs if e not in _exclude]:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                ha_t = ha_cool_direct if eid in self._direct_eids else ha_target
                shift = self._head_shift(eid, "cool")
                if shift:
                    ha_t = celsius_to_ha_temp(self.hass, max(ac_cool_boost, ac_cool_target + shift))
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "cool"})
                await self._call(
                    "set_temperature",
                    {"entity_id": eid, "temperature": ha_t, "hvac_mode": "cool"},
                    temp_intent="cool",
                    deadband=self._proportional_deadband(eid, current_temp, effective_target),
                )
            for eid in thermostats:
                if eid in _forced_off:
                    await self._idle_device(self.hass, eid, self._devices, area_id=self._area_id, targets=targets)
                    continue
                await self._call("set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"})
        elif mode == MODE_IDLE:
            # Respect auxiliary-mode exclusions here as well.  fan_only/dry
            # are thermally idle, but the AC must not receive an intermediate
            # OFF before the auxiliary mode is applied.
            for eid in [e for e in thermostats + self.acs if e not in _exclude]:
                if eid in _forced_on:
                    # Compressor min-run: keep the device running. Its last active
                    # setpoint does that; falling back to the room target at once
                    # would stop units whose own sensor reads the room as already
                    # warm/cold enough (#436). Only a target that changed on purpose
                    # (eco override, vacation, schedule off) is passed on.
                    await self._async_hold_retarget(
                        eid, targets, current_temp, modulating=eid in (modulating_eids or ())
                    )
                    _LOGGER.debug(
                        "Area '%s': keeping '%s' active (compressor min-run protection)",
                        self._area_id,
                        eid,
                    )
                    continue
                fan_only_conditions_met = self._fan_only_conditions_met(eid)
                preserve_physical_fan_only = (
                    fan_only_conditions_met and not force_off and (not window_open or keep_fan_on_window_open)
                )
                await self._idle_device(
                    self.hass,
                    eid,
                    self._devices,
                    area_id=self._area_id,
                    targets=targets,
                    force_off=force_off,
                    window_open=window_open,
                    preserve_fan_only=preserve_physical_fan_only,
                    fan_only_conditions_met=fan_only_conditions_met,
                )

    def _proportional_deadband(self, eid: str, current_temp: float | None, effective_target: float) -> float | None:
        """Deadband for a proportional setpoint send; None marks a send that is not proportional.

        Direct-mode devices and managed mode get None. A proportional send gets
        0.0 (exact comparison) in the comfort regime (approach_rate >= 1.0) and a
        threshold in the gentle regime, finer near target so the final approach
        stays regulated. ``_call`` also applies the setpoint dwell to every
        proportional send.
        """
        if eid in self._direct_eids or not self.has_external_sensor or current_temp is None:
            return None
        if self._approach_rate >= 1.0:
            return 0.0
        if abs(current_temp - effective_target) <= 1.0:
            return PROPORTIONAL_DEADBAND_NEAR_TARGET_C
        return PROPORTIONAL_DEADBAND_C

    def _current_target_pair(self) -> tuple[float | None, float | None]:
        targets = self._idle_targets
        return (targets.heat, targets.cool) if targets is not None else (None, None)

    def _proportional_dwell_active(
        self, eid: str, service: str, data: dict, state: Any, deadband: float | None
    ) -> bool:
        """True when a recomputed proportional setpoint has to wait for the dwell to end.

        The proportional power follows a 5-min deadbeat law, so one 0.1 K sensor
        step moves the setpoint by 2 K or more. Resent every 30 s cycle that
        exhausts the radio duty cycle and battery of a Zigbee TRV (#317) while a
        radiator cannot follow anyway. The dwell keeps the last value for one MPC
        block. Never delayed: the first setpoint after any other command (mode
        change, idle, hold), a changed room target, a device that is not running in
        the commanded mode, and devices without usable state.
        """
        if service != "set_temperature" or deadband is None or not _carries_setpoint(data):
            return False
        if state is None or _should_use_cache(state):
            return False
        record = _proportional_sent.get(eid)
        if record is None or _now() - record[0] >= PROPORTIONAL_SETPOINT_DWELL_SECONDS:
            return False
        if _last_commands.get(eid) != record[2]:
            return False  # another command went to the device since
        sent_heat, sent_cool = record[1]
        heat, cool = self._current_target_pair()
        if _target_moved(sent_heat, heat) or _target_moved(sent_cool, cool):
            return False
        desired_mode = data.get("hvac_mode")
        if desired_mode is not None:
            return bool(state.state == desired_mode)
        return bool(state.state != "off")

    async def _call(self, service: str, data: dict, *, temp_intent: str = "", deadband: float | None = None) -> bool:
        """Send a climate service call unless the device already holds the value.

        Returns True when the device has (or already had) the value, False when nothing
        went out (unsupported mode, failed call).
        """
        eid = data.get("entity_id")
        state = self.hass.states.get(eid) if eid else None

        # Delegate "turn off" to fallback-aware helper (handles heat-only TRVs)
        if service == "set_hvac_mode" and data.get("hvac_mode") == "off" and eid:
            self.commanded_on.discard(eid)
            await self._idle_device(
                self.hass,
                eid,
                self._devices,
                area_id=self._area_id,
                targets=self._idle_targets,
                force_off=self._force_off,
                window_open=self._window_open,
                fan_only_conditions_met=self._fan_only_conditions_met(eid),
            )
            return True

        if eid and is_held(eid):
            self.commanded_on.discard(eid)
            return False

        # Resolve hvac_mode to a supported mode (handles auto-only devices)
        if service == "set_hvac_mode" and state:
            hvac_modes = state.attributes.get("hvac_modes") or []
            resolved = resolve_hvac_mode(data["hvac_mode"], hvac_modes)
            if resolved is None:
                if not has_reliable_hvac_modes(state):
                    if (
                        state.state == "off"
                        and data["hvac_mode"] not in ("off", "fan_only")
                        and "fan_only" in hvac_modes
                    ):
                        resolved = "fan_only"
                        _LOGGER.debug(
                            "Area '%s': device '%s' is off with incomplete modes, pre-activating via fan_only (#135)",
                            self._area_id,
                            eid,
                        )
                    else:
                        resolved = data["hvac_mode"]
                        _LOGGER.debug(
                            "Area '%s': device '%s' has incomplete modes, sending '%s' directly",
                            self._area_id,
                            eid,
                            resolved,
                        )
                else:
                    _LOGGER.debug(
                        "Area '%s': device '%s' does not support '%s' or any fallback, skipping",
                        self._area_id,
                        eid,
                        data["hvac_mode"],
                    )
                    return False
            if resolved != data["hvac_mode"]:
                _LOGGER.debug(
                    "Area '%s': device '%s' resolved '%s' -> '%s'",
                    self._area_id,
                    eid,
                    data["hvac_mode"],
                    resolved,
                )
                data = {**data, "hvac_mode": resolved}

        # Resolve hvac_mode bundled with set_temperature (#337).  Sending the
        # mode atomically with the temperature prevents integrations that
        # build device commands from a stale power cache (e.g. midea_ac_lan)
        # from turning the device back off right after set_hvac_mode.  When
        # the device reports modes that exclude the desired one with no
        # fallback (e.g. ["off", "fan_only"], #100/#135) the key is dropped
        # and the previous two-call behavior is kept.  An empty hvac_modes
        # list keeps the raw mode, mirroring the set_hvac_mode direct-send
        # path for devices with unreliable mode reporting.
        if service == "set_temperature" and "hvac_mode" in data and state:
            hvac_modes = state.attributes.get("hvac_modes") or []
            resolved = resolve_hvac_mode(data["hvac_mode"], hvac_modes)
            if resolved is None:
                data = {k: v for k, v in data.items() if k != "hvac_mode"}
            elif resolved != data["hvac_mode"]:
                data = {**data, "hvac_mode": resolved}

        # Clamp temperature to device min/max range (before redundancy check
        # so that e.g. 30°C clamped to 25°C is correctly seen as redundant
        # when the device is already at 25°C)
        if service == "set_temperature" and state and "temperature" in data:
            dev_min = state.attributes.get("min_temp")
            dev_max = state.attributes.get("max_temp")
            temp = data["temperature"]
            if dev_max is not None and temp > dev_max:
                data = {**data, "temperature": dev_max}
            if dev_min is not None and temp < dev_min:
                data = {**data, "temperature": dev_min}

        # Adapt for dual-setpoint devices (e.g. Bosch BTH-RM230Z):
        # when device exposes target_temp_low/high, convert single temperature
        # to the appropriate range format based on the caller's intent.
        if (
            service == "set_temperature"
            and state
            and "temperature" in data
            and temp_intent
            and state.attributes.get("target_temp_low") is not None
        ):
            temp = data["temperature"]
            dev_max = state.attributes.get("max_temp", temp)
            dev_min = state.attributes.get("min_temp", temp)
            if temp_intent == "heat":
                cur_high = state.attributes.get("target_temp_high")
                if cur_high is None:  # attribute present but null on some devices
                    cur_high = dev_max if dev_max is not None else temp
                data = {k: v for k, v in data.items() if k != "temperature"}
                data["target_temp_low"] = temp
                data["target_temp_high"] = max(temp, cur_high)
            elif temp_intent == "cool":
                cur_low = state.attributes.get("target_temp_low", dev_min)
                data = {k: v for k, v in data.items() if k != "temperature"}
                data["target_temp_low"] = min(temp, cur_low)
                data["target_temp_high"] = temp

        # Clamp dual-setpoint data to device min/max
        if service == "set_temperature" and state and "target_temp_low" in data:
            dev_min = state.attributes.get("min_temp")
            dev_max = state.attributes.get("max_temp")
            if dev_min is not None and data["target_temp_low"] < dev_min:
                data = {**data, "target_temp_low": dev_min}
            if dev_max is not None and data["target_temp_high"] > dev_max:
                data = {**data, "target_temp_high": dev_max}

        # Snap to device's target_temp_step (e.g. 1.0 for ACs that only accept integers)
        if service == "set_temperature" and state:
            fallback_step = 1.0 if eid in self.acs else (0.5 if eid in self.thermostats else None)
            raw_step = state.attributes.get("target_temp_step", fallback_step)
            step = float(raw_step) if raw_step is not None else None
            if step is not None:
                dev_min = state.attributes.get("min_temp")
                dev_max = state.attributes.get("max_temp")
                if "temperature" in data:
                    t = _snap_to_step(data["temperature"], step, self.hass)
                    if dev_max is not None and t > dev_max:
                        t = dev_max
                    if dev_min is not None and t < dev_min:
                        t = dev_min
                    data = {**data, "temperature": t}
                if "target_temp_low" in data:
                    lo = _snap_to_step(data["target_temp_low"], step, self.hass)
                    if dev_min is not None and lo < dev_min:
                        lo = dev_min
                    data = {**data, "target_temp_low": lo}
                if "target_temp_high" in data:
                    hi = _snap_to_step(data["target_temp_high"], step, self.hass)
                    if dev_max is not None and hi > dev_max:
                        hi = dev_max
                    data = {**data, "target_temp_high": hi}

        # --- Redundancy: primary (device state) then fallback (sent cache) ---
        skip = False
        if state:
            if service == "set_hvac_mode" and state.state == data.get("hvac_mode"):
                skip = True
            elif service == "set_temperature" and data.get("hvac_mode") in (None, state.state):
                # A bundled hvac_mode the device is not in yet is never redundant.
                # Dual-setpoint (range) devices: proportional deadband is intentionally
                # NOT applied here — it only governs single-setpoint gentle-regime sends.
                if "target_temp_low" in data:
                    cur_low = state.attributes.get("target_temp_low")
                    cur_high = state.attributes.get("target_temp_high")
                    des_low = data.get("target_temp_low")
                    des_high = data.get("target_temp_high")
                    if (
                        cur_low is not None
                        and des_low is not None
                        and cur_high is not None
                        and des_high is not None
                        and round(cur_low, 1) == round(des_low, 1)
                        and round(cur_high, 1) == round(des_high, 1)
                    ):
                        skip = True
                else:
                    current = state.attributes.get("temperature")
                    desired = data.get("temperature")
                    if current is not None and desired is not None:
                        if deadband is not None and deadband > 0.0:
                            ha_deadband = celsius_delta_to_ha(self.hass, deadband)
                            if abs(float(current) - float(desired)) < ha_deadband:
                                skip = True
                        elif round(current, 1) == round(desired, 1):
                            skip = True

        # Fallback: check sent-command cache (for IR devices without state feedback).
        # Proportional deadband is intentionally NOT applied here — it is anchored to
        # live device state, while this branch handles IR/no-state devices via the cache.
        if not skip and eid and _should_use_cache(state):
            cached = _last_commands.get(eid)
            if cached is not None and cached.get("service") == service:
                if service == "set_hvac_mode":
                    if cached.get("hvac_mode") == data.get("hvac_mode"):
                        skip = True
                elif service == "set_temperature" and cached.get("hvac_mode") == data.get("hvac_mode"):
                    if "target_temp_low" in data:
                        c_low = cached.get("target_temp_low")
                        c_high = cached.get("target_temp_high")
                        d_low = data.get("target_temp_low")
                        d_high = data.get("target_temp_high")
                        if (
                            c_low is not None
                            and d_low is not None
                            and c_high is not None
                            and d_high is not None
                            and round(c_low, 1) == round(d_low, 1)
                            and round(c_high, 1) == round(d_high, 1)
                        ):
                            skip = True
                    else:
                        c_temp = cached.get("temperature")
                        d_temp = data.get("temperature")
                        if c_temp is not None and d_temp is not None and round(c_temp, 1) == round(d_temp, 1):
                            skip = True

        activates = data.get("hvac_mode") in _ACTIVE_HVAC_MODES
        if not skip and eid and self._proportional_dwell_active(eid, service, data, state, deadband):
            _LOGGER.debug(
                "Area '%s': keeping proportional setpoint on '%s' (changed less than %ds ago)",
                self._area_id,
                eid,
                PROPORTIONAL_SETPOINT_DWELL_SECONDS,
            )
            skip = True
        if skip:
            if eid and activates:
                self.commanded_on.add(eid)
            return True

        try:
            sent = await async_climate_call(
                self.hass,
                service,
                data,
                blocking=True,
                context=make_roommind_context(),
            )
            if not sent:
                if eid:
                    self.commanded_on.discard(eid)
                return False
            if eid:
                _last_commands[eid] = _cache_entry(service, data)
                if deadband is not None and service == "set_temperature" and _carries_setpoint(data):
                    _proportional_sent[eid] = (_now(), self._current_target_pair(), _last_commands[eid])
                else:
                    _proportional_sent.pop(eid, None)
                if activates:
                    self.commanded_on.add(eid)
            return True
        except Exception:
            self.commanded_on.discard(eid)
            _LOGGER.warning(
                "Area '%s': climate.%s failed on '%s'",
                self._area_id,
                service,
                data.get("entity_id"),
                exc_info=True,
            )
            return False
