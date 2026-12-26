"""WebSocket API for RoomMind room CRUD operations."""

from __future__ import annotations

import logging
import math
import time
from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    ADAPTIVE_COMFORT_MAX_OFFSET_LIMIT,
    ADAPTIVE_COMFORT_MAX_SENSITIVITY,
    BANGBANG_HEAT_HYSTERESIS,
    CAPACITY_PRIORITIES,
    CLIMATE_MODES,
    CONFLICT_RESOLUTIONS,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_COMPRESSOR_MIN_OFF_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    DEFAULT_CONFLICT_RESOLUTION,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_PET_COMFORT_HEAT,
    DOMAIN,
    HEAT_SOURCE_HYSTERESIS,
    MAX_CO2_THRESHOLD,
    MIN_CO2_THRESHOLD,
    MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES,
    MOLD_SURFACE_RH_EARLY,
    OVERRIDE_TYPES,
    VENTILATION_DOMAINS,
    build_override_live,
    is_override_suppressed,
)
from .control.adaptive_comfort import EXPOSURES
from .control.direct_valve import async_release_valve
from .services.analytics_service import (
    _compute_target_forecast,  # noqa: F401 - re-exported for tests
    _csv_to_points,  # noqa: F401 - re-exported for tests
    _safe_float,  # noqa: F401 - re-exported for tests
    build_analytics_data,
    build_comparison_data,
)
from .services.heating_cost import compare_costs
from .services.heating_report import build_report
from .utils.area_utils import rooms_with_area, rooms_without_area
from .utils.comfort_insights import profile_targets
from .utils.device_utils import (
    VALID_DEVICE_TYPES,
    VALID_HEATING_SYSTEM_TYPES,
    VALVE_CLOSING_MODES,
    ValveEntities,
    configured_valves,
    get_ac_eids,
    get_valve_entities,
    is_ac_type,
)
from .utils.heat_source_choice import FOLLOW_HOUSE
from .utils.heat_source_choice import MODES as HEAT_SOURCE_MODES
from .utils.heat_source_strategy import FALLBACKS as STRATEGY_FALLBACKS
from .utils.heat_source_strategy import STRATEGIES, fallback_key
from .utils.heat_source_strategy import configured as configured_strategy
from .utils.history_store import is_safe_area_id
from .utils.room_insights import build_decision_reasons, build_room_readiness

_LOGGER = logging.getLogger(__name__)


def _finite(value: float) -> float:
    """Reject NaN and +/-inf, which pass every vol.Range check."""
    if not math.isfinite(value):
        raise vol.Invalid("must be a finite number")
    return value


_FLOAT = vol.All(vol.Coerce(float), _finite)
# Temperatures arrive in Celsius: the frontend converts with toCelsius().
_TEMP_C = vol.All(_FLOAT, vol.Range(min=5, max=35))
_COMFORT_OFFSET = vol.All(_FLOAT, vol.Range(min=0, max=ADAPTIVE_COMFORT_MAX_OFFSET_LIMIT))
_CLIMATE_ENTITY = cv.entity_domain("climate")
_COMFORT_PROFILE_SCHEMA = vol.Schema(
    {
        vol.Optional("heat_target"): _TEMP_C,
        vol.Optional("cool_target"): _TEMP_C,
        vol.Optional("humidity_target"): vol.All(_FLOAT, vol.Range(min=30, max=80)),
        vol.Optional("fan_mode"): str,
        vol.Optional("label"): str,
    }
)
# (heat, cool) pairs that must keep cool >= heat, like override/set.
_HEAT_COOL_PAIRS = (
    ("comfort_heat", "comfort_cool"),
    ("eco_heat", "eco_cool"),
    ("logical_heat_target", "logical_cool_target"),
    ("vacation_heat", "vacation_cool"),
)


def _validate_device_idle_action(device: dict) -> dict:
    """Enforce type-specific idle_action constraints.

    idle_action="low" lowers the setpoint to min_temp while keeping the
    device in its active hvac_mode. For ACs this would cool continuously
    toward the minimum, which is never the intent. Restrict "low" to TRVs.
    """
    if is_ac_type(device) and device.get("idle_action") == "low":
        raise vol.Invalid("idle_action='low' is only supported for TRVs (type='trv')")
    return device


def _number_entity_or_empty(value: object) -> str:
    """A ``number.*`` entity id, or "" for none."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not value.startswith("number."):
        raise vol.Invalid("must be a number entity")
    return value


def _validate_device_valve(device: dict) -> dict:
    """Direct valve control (#413) is for TRVs; it takes effect once both degree entities are set."""
    opening, closing = device.get("valve_opening_entity"), device.get("valve_closing_entity")
    if (opening or closing) and device.get("type") != "trv":
        raise vol.Invalid("direct valve control is only supported for TRVs (type='trv')")
    if closing and closing == opening:
        raise vol.Invalid("valve_opening_entity and valve_closing_entity must differ")
    return device


async def _async_release_dropped_valves(
    hass: HomeAssistant, area_id: str, old: dict[str, ValveEntities], new: dict[str, ValveEntities]
) -> None:
    """Hand valves RoomMind no longer controls back to their TRVs (#413).

    Nobody else would: without the config RoomMind does not know these number entities
    any more, and the valve would stay pinned where it was last set. A changed closing
    mode alone is left to the next cycle (#482): a release in the old mode would open a
    TRV-ZBT fully while it idles.
    """
    # Another stored room driving the same TRV or number entities keeps the valve
    others = configured_valves({aid: r for aid, r in hass.data[DOMAIN]["store"].get_rooms().items() if aid != area_id})
    shared_numbers = {eid for v in others.values() for eid in v[:2]}
    for climate_eid, valve in old.items():
        kept = new.get(climate_eid)
        if kept is not None and kept[:2] == valve[:2]:
            continue
        if climate_eid in others or shared_numbers & set(valve[:2]):
            continue
        try:
            await async_release_valve(
                hass,
                climate_eid,
                valve.opening,
                valve.closing,
                area_id=area_id,
                hand_back=True,
                idle_opening=valve.idle_opening,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Room '%s': releasing the valve of '%s' failed", area_id, climate_eid, exc_info=True)


if TYPE_CHECKING:
    from homeassistant.components.websocket_api import ActiveConnection

    from .coordinator import RoomMindCoordinator


def _get_coordinator(hass: HomeAssistant) -> RoomMindCoordinator | None:
    """Return the RoomMindCoordinator from hass.data, or None."""
    coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
    return coordinator


_ROOM_SAVE_FIELDS = (
    "co2_sensor",
    "co2_threshold",
    "voc_sensor",
    "voc_threshold",
    "ventilation_entity",
    "thermostats",
    "acs",
    "devices",
    "temperature_sensor",
    "humidity_sensor",
    "dehumidifier",
    "dry_entity_type",
    "occupancy_sensors",
    "climate_mode",
    "schedules",
    "schedule_selector_entity",
    "window_sensors",
    "window_open_delay",
    "window_close_delay",
    "keep_fan_only_on_window_open",
    "comfort_temp",
    "eco_temp",
    "comfort_heat",
    "comfort_cool",
    "eco_heat",
    "eco_cool",
    "presence_persons",
    "display_name",
    "heating_system_type",
    "covers",
    "covers_auto_enabled",
    "covers_deploy_threshold",
    "covers_min_position",
    "covers_outdoor_min_temp",
    "covers_override_minutes",
    "cover_schedules",
    "cover_schedule_selector_entity",
    "cover_orientations",
    "covers_night_close",
    "covers_night_close_elevation",
    "covers_night_close_offset_minutes",
    "covers_night_position",
    "covers_snap_deploy",
    "cover_min_positions",
    "ignore_presence",
    "pet_comfort_enabled",
    "pet_comfort_heat",
    "pet_comfort_cool",
    "pet_night_heat",
    "pet_priority",
    "vacation_heat",
    "vacation_cool",
    "is_outdoor",
    "heat_source_orchestration",
    "heat_source_primary_delta",
    "heat_source_outdoor_threshold",
    "heat_source_ac_min_outdoor",
    "native_heat_source",
    "heat_pump_power_watts",
    "heat_source_boiler_outdoor_threshold",
    "heat_source_heat_pump_outdoor_threshold",
    "heat_source_hybrid_delta",
    "heat_source_hysteresis",
    "heat_source_min_dwell_minutes",
    "heat_source_strategy",
    "capacity_priority",
    "capacity_priority_entity",
    *(fallback_key(name) for name in STRATEGY_FALLBACKS),
    "valve_protection_exclude",
    "climate_control_enabled",
    "logical_heat_target",
    "logical_cool_target",
    "room_hvac_mode",
    "room_fan_mode",
    "room_swing_mode",
    "room_swing_horizontal_mode",
    "night_mode_enabled",
    "night_start",
    "night_end",
    "night_heat_delta",
    "night_cool_delta",
    "night_ramp_minutes",
    "night_fan_mode",
    "smart_ventilation_enabled",
    "smart_ventilation_minutes",
    "smart_ventilation_max_humidity",
    "mold_f_rsi",
    "smart_ventilation_max_temp_delta",
    "smart_ventilation_fan_mode",
    "window_smart_recovery_enabled",
    "window_recovery_ramp_minutes",
    "preconditioning_enabled",
    "residual_control_enabled",
    "humidity_comfort_enabled",
    "humidity_target",
    "humidity_tolerance",
    "humidity_priority",
    "humidity_season_targets",
    "active_profile",
    "comfort_profiles",
    "anomaly_detection_enabled",
    "anomaly_max_run_minutes",
    "anomaly_target_error_c",
    "cold_alert_temperature",
    "cold_alert_minutes",
    "adaptive_comfort_mode",
    "adaptive_comfort_sensitivity",
    "adaptive_comfort_max_offset",
    "adaptive_comfort_exposure",
    "adaptive_comfort_surface_sensor",
)

_SETTINGS_SAVE_FIELDS = (
    "outdoor_temp_sensor",
    "outdoor_humidity_sensor",
    "outdoor_cooling_min",
    "outdoor_heating_max",
    "comfort_weight",
    "weather_entity",
    "outdoor_unavailable_notify",
    "climate_control_active",
    "temperature_rounding_mode",
    "learning_disabled_rooms",
    "hidden_rooms",
    "vacation_temp",
    "vacation_until",
    "vacation_cool",
    "vacation_cooling_enabled",
    "vacation_mold_boost",
    "prediction_enabled",
    "presence_enabled",
    "presence_persons",
    "presence_away_action",
    "presence_clears_override",
    "pet_comfort_enabled",
    "pet_presence_mode",
    "pet_presence_entities",
    "pet_presence_fallback",
    "pet_presence_max_age_hours",
    "pet_manual_present",
    "pet_away_delay_minutes",
    "pet_comfort_heat",
    "pet_comfort_cool",
    "pet_night_behavior",
    "pet_night_heat",
    "pet_vacation_behavior",
    "expected_return_entity",
    "pet_notifications_enabled",
    "pet_alert_minutes",
    "pet_alert_deviation",
    "pet_max_temperature",
    "schedule_off_action",
    "valve_protection_enabled",
    "valve_protection_interval_days",
    "ac_head_offset_enabled",
    "mold_detection_enabled",
    "mold_humidity_threshold",
    "mold_sustained_minutes",
    "mold_notification_cooldown",
    "mold_notifications_enabled",
    "mold_notification_targets",
    "mold_prevention_enabled",
    "mold_prevention_sustained_minutes",
    "mold_prevention_dehumidification_enabled",
    "mold_prevention_dry_min_temperature",
    "mold_night_start_rh",
    "mold_night_hysteresis",
    "mold_prevention_notify_enabled",
    "mold_prevention_notify_targets",
    "window_open_notification_minutes",
    "room_order",
    "group_by_floor",
    "compressor_groups",
    "boiler_entity",
    "boiler_control_type",
    "boiler_startup_delay_seconds",
    "boiler_shutdown_delay_seconds",
    "hydraulic_bypass_entities",
    "hydraulic_bypass_open_temperature",
    "hydraulic_bypass_child_lock",
    "boiler_min_demand_rooms",
    "boiler_min_open_valves",
    "boiler_min_radiator_watts",
    "boiler_demand_unit",
    "boiler_min_run_minutes",
    "boiler_min_off_minutes",
    "boiler_fault_retry_minutes",
    "boiler_max_wait_minutes",
    "boiler_alert_minutes",
    "power_budget_enabled",
    "power_sensor",
    "power_sensor_mode",
    "power_budget_max_watts",
    "power_budget_reserve_watts",
    "power_budget_unavailable_behavior",
    "energy_price_per_kwh",
    "gas_price_per_m3",
    "gas_kwh_per_m3",
    "boiler_efficiency_percent",
    "heat_pump_cop_warm",
    "heat_pump_cop_cold",
    "heat_source_outdoor_hysteresis",
    "heat_source_min_switch_minutes",
    "power_wait_radiator_minutes",
    "power_overload_shedding",
    "heat_source_choice_minutes",
    "adaptive_comfort_enabled",
    "adaptive_comfort_max_offset",
    "adaptive_comfort_solar_enabled",
    "adaptive_comfort_radiant_enabled",
    "adaptive_comfort_forecast_enabled",
    "adaptive_comfort_cloud_sensor",
    "adaptive_comfort_irradiance_sensor",
    "adaptive_comfort_smoothing_minutes",
    "adaptive_comfort_deadband",
    "adaptive_comfort_rate",
)


# _safe_float, _csv_to_points and _compute_target_forecast are imported from
# .services.analytics_service (see imports above) and re-exported so that
# existing callers (incl. tests) keep working.


def _compute_anyone_home(hass: HomeAssistant, settings: dict) -> bool:
    """Return True if at least one tracked person is home (or fail-safe)."""
    from .utils.presence_utils import is_presence_away

    return not is_presence_away(hass, {}, settings)  # all away


def _validate_no_own_entities(config: dict, own_prefix: str) -> str | None:
    """Check that no RoomMind-owned entities are assigned. Returns error message or None."""
    for field in ("thermostats", "acs", "window_sensors", "covers", "occupancy_sensors"):
        for eid in config.get(field, []):
            if eid.split(".", 1)[-1].startswith(own_prefix):
                return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    for device in config.get("devices", []):
        eid = device.get("entity_id", "")
        if eid.split(".", 1)[-1].startswith(own_prefix):
            return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    for field in ("temperature_sensor", "humidity_sensor", "co2_sensor", "voc_sensor", "ventilation_entity"):
        eid = config.get(field, "")
        if eid and eid.split(".", 1)[-1].startswith(own_prefix):
            return f"Cannot assign RoomMind's own entity '{eid}' to a room"
    return None


def _validate_no_duplicate_devices(config: dict) -> str | None:
    """Check for duplicate entity_ids in devices[]. Returns error message or None."""
    device_eids = [d["entity_id"] for d in config.get("devices", [])]
    if len(device_eids) != len(set(device_eids)):
        return "devices[] contains duplicate entity_ids"
    return None


def _validate_dehumidifier(hass: HomeAssistant, area_id: str, room: dict, rooms: dict) -> str | None:
    """Validate the merged registration, including unchanged device fields."""
    if room.get("is_outdoor") and any(
        area_id in (r.get("dehumidifier") or {}).get("served_area_ids", []) for r in rooms.values()
    ):
        return "Remove this room from dehumidifier groups before making it outdoor"
    config = room.get("dehumidifier")
    if not config:
        return None
    eid = config["entity_id"]
    domain = eid.split(".", 1)[0]
    if domain not in ("humidifier", "switch") or not valid_entity_id(eid):
        return "Select a humidifier dehumidifier or switch entity"
    if eid.split(".", 1)[1].startswith(f"{DOMAIN}_"):
        return "Cannot assign RoomMind's own dehumidifier entity"
    entry = er.async_get(hass).async_get(eid)
    if entry is not None and entry.platform == DOMAIN:
        return "Cannot assign RoomMind's own entity"
    if room.get("is_outdoor"):
        return "A dehumidifier must be hosted in an indoor room"
    for owner, other in rooms.items():
        if owner != area_id and (other.get("dehumidifier") or {}).get("entity_id") == eid:
            return "This dehumidifier is already registered in another room"
    for served in config.get("served_area_ids", []):
        if served != area_id and (served not in rooms or rooms[served].get("is_outdoor")):
            return "Served rooms must be configured indoor rooms"
    state = hass.states.get(eid)
    if domain == "humidifier" and state is not None and state.attributes.get("device_class") != "dehumidifier":
        return "The selected humidifier must have device class dehumidifier"
    if (
        0
        < config.get("vacation_max_minutes", 0)
        < max(config.get("min_run_minutes", 0), MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES)
    ):
        return "The daily vacation limit must be 0 or at least the minimum run time (20 minutes or more)"
    if config.get("vacation_cycle_minutes", 1440) < max(
        config.get("min_run_minutes", 0), MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES
    ):
        return "A vacation cycle must last at least the minimum run time (20 minutes or more)"
    if config.get("vacation_stop_rh", 0) >= config.get("vacation_start_rh", MOLD_SURFACE_RH_EARLY):
        return "The vacation stop must be below the vacation start (65% when empty)"
    return None


# ---------------------------------------------------------------------------
# List rooms
# ---------------------------------------------------------------------------


@websocket_api.websocket_command({vol.Required("type"): "roommind/rooms/list"})
@websocket_api.async_response
async def websocket_list_rooms(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return all rooms with current state."""
    store = hass.data[DOMAIN]["store"]
    stored = store.get_rooms()
    # A room whose area was deleted rests (#494): listed apart, so it can be deleted
    rooms = rooms_with_area(hass, stored)
    rooms_resting = [
        {"area_id": area_id, "display_name": room.get("display_name") or area_id}
        for area_id, room in rooms_without_area(hass, stored).items()
    ]

    # Merge live state from coordinator
    coordinator = _get_coordinator(hass)
    # If coordinator has no data yet but rooms exist, trigger an immediate refresh
    if coordinator and rooms and not coordinator.rooms:
        await coordinator.async_request_refresh()
    live_states = coordinator.rooms if coordinator else {}

    # Outdoor temperature availability gates EKF training (#301).  Surface the
    # paused state per room so the frontend can show an explanatory badge.
    outdoor_available = coordinator is not None and coordinator.outdoor_temp_effective is not None
    settings = store.get_settings()
    learning_disabled = set(settings.get("learning_disabled_rooms", []))

    # Build response: config + live state per room
    # Override fields are computed from the store (always up-to-date) rather
    # than from the coordinator (which refreshes on a 10s cycle).
    result = {}
    for area_id, room_config in rooms.items():
        room_data = dict(room_config)
        live = live_states.get(area_id, {})
        # Managed Mode rooms (no temperature_sensor) never train the EKF, so
        # surfacing "learning paused" would be misleading.
        has_external_sensor = bool(room_config.get("temperature_sensor"))
        if (
            not outdoor_available
            and has_external_sensor
            and area_id not in learning_disabled
            and not room_config.get("is_outdoor", False)
        ):
            learning_paused_reason: str | None = "outdoor_unavailable"
        else:
            learning_paused_reason = None

        room_data["live"] = {
            "current_temp": live.get("current_temp"),
            "current_humidity": live.get("current_humidity"),
            "target_temp": live.get("target_temp"),
            "heat_target": live.get("heat_target"),
            "cool_target": live.get("cool_target"),
            "base_heat_target": live.get("base_heat_target"),
            "adaptive_comfort": live.get("adaptive_comfort"),
            "schedule_temp_warnings": live.get("schedule_temp_warnings", []),
            "recent_temps": coordinator.recent_temps.get(area_id) if coordinator else [],
            "mode": live.get("mode", "idle"),
            "heating_power": live.get("heating_power", 0),
            "device_setpoint": live.get("device_setpoint"),
            "window_open": live.get("window_open", False),
            "window_pending": live.get("window_pending", False),
            **build_override_live(
                room_config,
                suppressed=is_override_suppressed(room_config, settings, live.get("presence_away", False)),
            ),
            "active_schedule_index": live.get("active_schedule_index", -1),
            "confidence": live.get("confidence"),
            "mpc_active": live.get("mpc_active", False),
            "presence_away": live.get("presence_away", False),
            "target_reason": live.get("target_reason", ""),
            "vacation_mold_boost": live.get("vacation_mold_boost", 0),
            "mold_risk_level": live.get("mold_risk_level", "ok"),
            "mold_surface_rh": live.get("mold_surface_rh"),
            "mold_prevention_active": live.get("mold_prevention_active", False),
            "mold_prevention_reason": live.get("mold_prevention_reason"),
            "humidity_problem": live.get("humidity_problem"),
            "mold_exposure_hours_7d": live.get("mold_exposure_hours_7d"),
            "mold_prevention_strategy": live.get("mold_prevention_strategy"),
            # Air quality for the dashboard hints (#267)
            "co2": live.get("co2"),
            "air_quality_bad": live.get("air_quality_bad", False),
            "air_quality_reason": live.get("air_quality_reason"),
            "air_ventilation_active": live.get("air_ventilation_active", False),
            "ac_power_w": live.get("ac_power_w"),
            "ac_energy_today_kwh": live.get("ac_energy_today_kwh"),
            "predicted_power_w": live.get("predicted_power_w"),
            "predicted_energy_1h_kwh": live.get("predicted_energy_1h_kwh"),
            "energy_learning_samples": live.get("energy_learning_samples", 0),
            "power_budget_estimates": live.get("power_budget_estimates", {}),
            "energy_prediction_confidence": live.get("energy_prediction_confidence"),
            "energy_cost_today_eur": live.get("energy_cost_today_eur"),
            "predicted_energy_cost_1h_eur": live.get("predicted_energy_cost_1h_eur"),
            "preconditioning_active": live.get("preconditioning_active", False),
            "preconditioning_started_at": live.get("preconditioning_started_at"),
            "preconditioning_planned_at": live.get("preconditioning_planned_at"),
            "ac_efficiency_status": live.get("ac_efficiency_status"),
            "ac_thermal_rate_c_per_h": live.get("ac_thermal_rate_c_per_h"),
            "ac_efficiency_reason": live.get("ac_efficiency_reason"),
            "ac_efficiency_outdoor_delta_c": live.get("ac_efficiency_outdoor_delta_c"),
            "ac_efficiency_target_delta_c": live.get("ac_efficiency_target_delta_c"),
            "window_open_minutes": live.get("window_open_minutes"),
            "window_impact_c": live.get("window_impact_c"),
            "window_recovery_minutes": live.get("window_recovery_minutes"),
            "window_recovery_progress": live.get("window_recovery_progress", 1),
            "comfort_score": live.get("comfort_score"),
            "anomalies": live.get("anomalies", []),
            "humidity_action": live.get("humidity_action", "idle"),
            "dehumidifier": live.get("dehumidifier", {"devices": [], "request": None, "assigned_entity_id": None}),
            "active_profile": live.get("active_profile", room_config.get("active_profile", "")),
            "power_budget_blocked": live.get("power_budget_blocked", False),
            "n_observations": live.get("n_observations", 0),
            "blind_position": live.get("blind_position"),
            "cover_auto_paused": live.get("cover_auto_paused", False),
            "cover_override_until": live.get("cover_override_until"),
            "cover_forced_reason": live.get("cover_forced_reason", ""),
            "cover_reason": live.get("cover_reason", ""),
            "active_cover_schedule_index": live.get("active_cover_schedule_index", -1),
            "active_heat_sources": live.get("active_heat_sources"),
            "learning_paused_reason": learning_paused_reason,
            "compressor_protection_active": live.get("compressor_protection_active", False),
            "compressor_protection_reason": live.get("compressor_protection_reason"),
            "compressor_protection_detail": live.get("compressor_protection_detail"),
            "capacity_priority": live.get("capacity_priority"),
            "smart_ventilation_active": live.get("smart_ventilation_active", False),
            "force_off": live.get("force_off", False),
            "heat_source_reason": live.get("heat_source_reason", "inactive"),
            "heat_source_choice": live.get("heat_source_choice", "auto"),
            "heat_source_strategy": live.get("heat_source_strategy", "auto"),
            "heat_source_strategy_configured": configured_strategy(room_config),
            "heat_source_response": live.get("heat_source_response"),
            "heat_source_changed_at": live.get("heat_source_changed_at"),
            "device_chain": live.get("device_chain", []),
        }
        room_data["readiness"] = build_room_readiness(room_config, settings, outdoor_available)
        room_data["profile_targets"] = profile_targets(room_config)
        room_data["live"]["decision_reasons"] = build_decision_reasons(room_data["live"])
        result[area_id] = room_data

    # Vacation state from settings
    vacation_until = settings.get("vacation_until")
    vacation_active = bool(vacation_until and time.time() < vacation_until)

    connection.send_result(
        msg["id"],
        {
            "rooms": result,
            "rooms_without_area": rooms_resting,
            # Countdowns in the browser compare against this, not against the device's own clock
            "server_time": time.time(),
            "outdoor_temp": coordinator.outdoor_temp_effective if coordinator else None,
            "outdoor_humidity": coordinator.outdoor_humidity if coordinator else None,
            "vacation_active": vacation_active,
            "heat_source_choice_minutes": settings.get("heat_source_choice_minutes", 120),
            "vacation_temp": settings.get("vacation_temp") if vacation_active else None,
            "vacation_until": vacation_until if vacation_active else None,
            # The house's values a room falls back to, also while no vacation runs
            "vacation_defaults": {
                "heat": settings.get("vacation_temp"),
                "cool": settings.get("vacation_cool"),
                "cooling_enabled": settings.get("vacation_cooling_enabled", True),
            },
            "hidden_rooms": settings.get("hidden_rooms", []),
            "room_order": settings.get("room_order", []),
            "group_by_floor": settings.get("group_by_floor", False),
            "control_mode": settings.get("control_mode", "bangbang"),
            "climate_control_active": settings.get("climate_control_active", True),
            "presence_enabled": settings.get("presence_enabled", False),
            "presence_persons": settings.get("presence_persons", []),
            "presence_away_action": settings.get("presence_away_action", "eco"),
            "presence_clears_override": settings.get("presence_clears_override", False),
            "schedule_off_action": settings.get("schedule_off_action", "eco"),
            "anyone_home": _compute_anyone_home(hass, settings),
            # None without Pet Comfort Mode: the panel shows nothing about it
            "occupancy": (
                coordinator.occupancy.as_dict() if coordinator and settings.get("pet_comfort_enabled", False) else None
            ),
            "pet_comfort": {
                "enabled": settings.get("pet_comfort_enabled", False),
                "heat": settings.get("pet_comfort_heat", DEFAULT_PET_COMFORT_HEAT),
                "cool": settings.get("pet_comfort_cool"),
                "night_heat": settings.get("pet_night_heat"),
                "night_behavior": settings.get("pet_night_behavior", "keep"),
            },
            "valve_protection_enabled": settings.get("valve_protection_enabled", False),
            "boiler_entity": settings.get("boiler_entity") or "",
            "hydraulic_bypass_entities": settings.get("hydraulic_bypass_entities", []),
            "compressor_groups": settings.get("compressor_groups", []),
        },
    )


# ---------------------------------------------------------------------------
# Save room (upsert: create or update)
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/rooms/save",
        vol.Required("area_id"): str,
        # Dashboard card: change an existing room only, never create one (it may be deleted)
        vol.Optional("update_only", default=False): bool,
        vol.Optional("thermostats"): [_CLIMATE_ENTITY],
        vol.Optional("acs"): [_CLIMATE_ENTITY],
        vol.Optional("devices"): [
            vol.All(
                {
                    vol.Required("entity_id"): _CLIMATE_ENTITY,
                    vol.Required("type"): vol.In(VALID_DEVICE_TYPES),
                    vol.Optional("role", default="auto"): vol.In(["primary", "secondary", "auto"]),
                    vol.Optional("heating_system_type", default=""): vol.In(VALID_HEATING_SYSTEM_TYPES),
                    vol.Optional("idle_action", default="off"): vol.In(["off", "fan_only", "setback", "low"]),
                    vol.Optional("idle_fan_mode", default="low"): str,
                    vol.Optional("adaptive_heating_fan"): bool,
                    vol.Optional("max_fan_mode"): vol.In(("", "low", "medium", "high")),
                    vol.Optional("heating_swing_mode"): vol.All(str, vol.Length(max=64)),
                    vol.Optional("cooling_swing_mode"): vol.All(str, vol.Length(max=64)),
                    vol.Optional("night_swing_mode"): vol.All(str, vol.Length(max=64)),
                    vol.Optional("fan_only_only_after_cooling", default=False): bool,
                    vol.Optional("fan_only_require_presence", default=False): bool,
                    vol.Optional("fan_only_require_schedule", default=False): bool,
                    vol.Optional("fan_only_seasons", default=[]): [vol.In(["spring", "summer", "autumn", "winter"])],
                    vol.Optional("setpoint_mode", default="proportional"): vol.In(["proportional", "direct"]),
                    vol.Optional("power_sensor_entity_id", default=""): str,
                    # Direct valve control (#413/#482): off until both number entities are set
                    vol.Optional("valve_opening_entity"): _number_entity_or_empty,
                    vol.Optional("valve_closing_entity"): _number_entity_or_empty,
                    vol.Optional("valve_closing_mode"): vol.In(VALVE_CLOSING_MODES),
                    vol.Optional("radiator_power_watts"): vol.All(_FLOAT, vol.Range(min=0, max=20000)),
                    # Missing = the boiler never opens this valve for other rooms
                    vol.Optional("boiler_support_max_temp"): vol.All(_FLOAT, vol.Range(min=10, max=25)),
                },
                _validate_device_idle_action,
                _validate_device_valve,
            )
        ],
        vol.Optional("temperature_sensor"): str,
        vol.Optional("humidity_sensor"): str,
        vol.Optional("co2_sensor"): str,
        vol.Optional("co2_threshold"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_CO2_THRESHOLD, max=MAX_CO2_THRESHOLD)
        ),
        vol.Optional("voc_sensor"): str,
        # In the sensor's own unit (index, ppb, µg/m³); None = the reading is shown, not judged
        vol.Optional("voc_threshold"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0.001, max=1e6))),
        vol.Optional("ventilation_entity"): vol.Any(
            "", vol.All(str, vol.Match(rf"^({'|'.join(VENTILATION_DOMAINS)})\.[a-z0-9_]+$"))
        ),
        vol.Optional("dehumidifier"): vol.Any(
            None,
            {
                vol.Required("entity_id"): str,
                vol.Optional("served_area_ids", default=list): [str],
                vol.Optional("mode", default="auto"): vol.In(("auto", "manual")),
                vol.Optional("min_run_minutes", default=5): vol.All(_FLOAT, vol.Range(min=0, max=1440)),
                vol.Optional("min_off_minutes", default=5): vol.All(_FLOAT, vol.Range(min=0, max=1440)),
                vol.Optional("power_watts", default=0): vol.All(_FLOAT, vol.Range(min=0, max=100000)),
                vol.Optional("tank_full_entity"): str,
                vol.Optional("fan_entity"): str,
                vol.Optional("max_fan_speed", default="high"): vol.In(("low", "medium", "high")),
                vol.Optional("quiet_media_player"): vol.Any("", cv.entity_domain("media_player")),
                vol.Optional("power_entity"): str,
                vol.Optional("start_mode", default=""): vol.All(str, vol.Length(max=64)),
                vol.Optional("laundry_mode", default=""): vol.All(str, vol.Length(max=64)),
                vol.Optional("laundry_fan_speed", default="high"): vol.In(("low", "medium", "high")),
                vol.Optional("laundry_minutes", default=180): vol.All(_FLOAT, vol.Range(min=1, max=1440)),
                # Absent = no limit; no null, which versions before 1.40 refuse on their next save
                vol.Optional("vacation_start_rh"): vol.All(_FLOAT, vol.Range(min=65, max=90)),
                vol.Optional("vacation_max_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=1440)),
                vol.Optional("vacation_stop_rh"): vol.All(_FLOAT, vol.Range(min=45, max=89)),
                vol.Optional("vacation_times"): vol.All([vol.Match(r"^([01]\d|2[0-3]):[0-5]\d\Z")], vol.Length(max=24)),
                vol.Optional("vacation_cycle_minutes"): vol.All(_FLOAT, vol.Range(min=20, max=1440)),
            },
        ),
        vol.Optional("dry_entity_type"): vol.In(["switch", "humidifier"]),
        vol.Optional("occupancy_sensors"): [str],
        vol.Optional("climate_mode"): vol.In(CLIMATE_MODES),
        vol.Optional("schedules"): [{vol.Required("entity_id"): str}],
        vol.Optional("schedule_selector_entity"): str,
        vol.Optional("window_sensors"): [str],
        vol.Optional("window_open_delay"): vol.All(vol.Coerce(int), vol.Clamp(min=0, max=3600)),
        vol.Optional("window_close_delay"): vol.All(vol.Coerce(int), vol.Clamp(min=0, max=3600)),
        vol.Optional("keep_fan_only_on_window_open"): bool,
        vol.Optional("comfort_temp"): _TEMP_C,
        vol.Optional("eco_temp"): _TEMP_C,
        vol.Optional("comfort_heat"): _TEMP_C,
        vol.Optional("comfort_cool"): _TEMP_C,
        vol.Optional("eco_heat"): _TEMP_C,
        vol.Optional("eco_cool"): _TEMP_C,
        vol.Optional("presence_persons"): [str],
        vol.Optional("display_name"): str,
        vol.Optional("heating_system_type"): vol.In(VALID_HEATING_SYSTEM_TYPES),
        vol.Optional("covers"): [str],
        vol.Optional("covers_auto_enabled"): bool,
        vol.Optional("covers_deploy_threshold"): vol.All(_FLOAT, vol.Range(min=0)),
        vol.Optional("covers_min_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=99)),
        vol.Optional("covers_outdoor_min_temp"): vol.Any(None, vol.All(_FLOAT, vol.Range(min=0, max=35))),
        vol.Optional("covers_override_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=480)),
        vol.Optional("cover_schedules"): [
            {
                vol.Required("entity_id"): str,
                vol.Optional("mode", default="force"): vol.In(["force", "gate"]),
            }
        ],
        vol.Optional("cover_schedule_selector_entity"): str,
        vol.Optional("cover_orientations"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=359))},
        vol.Optional("covers_night_close"): bool,
        vol.Optional("covers_night_close_elevation"): vol.All(_FLOAT, vol.Range(min=-18, max=10)),
        vol.Optional("covers_night_close_offset_minutes"): vol.All(vol.Coerce(int), vol.Range(min=-120, max=120)),
        vol.Optional("covers_night_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("covers_snap_deploy"): bool,
        vol.Optional("cover_min_positions"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=99))},
        vol.Optional("ignore_presence"): bool,
        vol.Optional("pet_comfort_enabled"): bool,
        vol.Optional("pet_comfort_heat"): vol.Any(None, _TEMP_C),  # None: the house's value
        vol.Optional("pet_comfort_cool"): vol.Any(None, _TEMP_C),
        vol.Optional("pet_night_heat"): vol.Any(None, _TEMP_C),
        vol.Optional("vacation_heat"): vol.Any(None, _TEMP_C),  # None: the house's value
        vol.Optional("vacation_cool"): vol.Any(None, _TEMP_C),
        vol.Optional("pet_priority"): bool,
        vol.Optional("is_outdoor"): bool,
        vol.Optional("valve_protection_exclude"): [str],
        vol.Optional("heat_source_orchestration"): bool,
        vol.Optional("heat_source_primary_delta"): vol.All(_FLOAT, vol.Range(min=0.5, max=5.0)),
        vol.Optional("heat_source_outdoor_threshold"): vol.All(_FLOAT, vol.Range(min=-20, max=25)),
        vol.Optional("heat_source_ac_min_outdoor"): vol.All(_FLOAT, vol.Range(min=-30, max=5)),
        vol.Optional("native_heat_source"): bool,
        vol.Optional("heat_pump_power_watts"): vol.All(_FLOAT, vol.Range(min=0, max=20000)),
        vol.Optional("heat_source_boiler_outdoor_threshold"): vol.All(_FLOAT, vol.Range(min=-30, max=20)),
        vol.Optional("heat_source_heat_pump_outdoor_threshold"): vol.All(_FLOAT, vol.Range(min=-20, max=35)),
        vol.Optional("heat_source_hybrid_delta"): vol.All(_FLOAT, vol.Range(min=0, max=10)),
        vol.Optional("heat_source_hysteresis"): vol.All(_FLOAT, vol.Range(min=0, max=5)),
        vol.Optional("heat_source_min_dwell_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=240)),
        vol.Optional("heat_source_strategy"): vol.In(STRATEGIES),
        vol.Optional("capacity_priority"): vol.In(CAPACITY_PRIORITIES),
        vol.Optional("capacity_priority_entity"): vol.Any(
            "", vol.All(str, vol.Match(r"^(schedule|input_boolean|binary_sensor)\.[a-z0-9_]+$"))
        ),
        vol.Optional("heat_source_fallback_unavailable"): bool,
        vol.Optional("heat_source_fallback_outdoor"): bool,
        vol.Optional("heat_source_fallback_power"): bool,
        vol.Optional("heat_source_fallback_deficit"): bool,
        vol.Optional("heat_source_fallback_response"): bool,
        vol.Optional("climate_control_enabled"): bool,
        vol.Optional("logical_heat_target"): _TEMP_C,
        vol.Optional("logical_cool_target"): _TEMP_C,
        vol.Optional("room_hvac_mode"): vol.Any(
            None, vol.In(["off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"])
        ),
        vol.Optional("room_fan_mode"): str,
        vol.Optional("room_swing_mode"): str,
        vol.Optional("room_swing_horizontal_mode"): str,
        vol.Optional("night_mode_enabled"): bool,
        vol.Optional("night_start"): vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$"),
        vol.Optional("night_end"): vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$"),
        vol.Optional("night_heat_delta"): vol.All(_FLOAT, vol.Range(min=-5, max=0)),
        vol.Optional("night_cool_delta"): vol.All(_FLOAT, vol.Range(min=0, max=5)),
        vol.Optional("night_ramp_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=240)),
        vol.Optional("night_fan_mode"): str,
        vol.Optional("smart_ventilation_enabled"): bool,
        vol.Optional("smart_ventilation_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        vol.Optional("smart_ventilation_max_humidity"): vol.All(_FLOAT, vol.Range(min=0, max=100)),
        vol.Optional("mold_f_rsi"): vol.All(_FLOAT, vol.Range(min=0.5, max=0.95)),
        vol.Optional("smart_ventilation_max_temp_delta"): vol.All(_FLOAT, vol.Range(min=0, max=5)),
        vol.Optional("smart_ventilation_fan_mode"): str,
        vol.Optional("window_smart_recovery_enabled"): bool,
        vol.Optional("window_recovery_ramp_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=120)),
        vol.Optional("preconditioning_enabled"): bool,
        vol.Optional("adaptive_comfort_mode"): vol.In(["global", "on", "off"]),
        vol.Optional("adaptive_comfort_sensitivity"): vol.All(
            _FLOAT, vol.Range(min=0, max=ADAPTIVE_COMFORT_MAX_SENSITIVITY)
        ),
        vol.Optional("adaptive_comfort_max_offset"): vol.Any(None, _COMFORT_OFFSET),
        # A list of directions since 1.37.2 ([] = auto); one direction or "auto" from older panels
        vol.Optional("adaptive_comfort_exposure"): vol.Any(
            vol.In(["auto", *EXPOSURES]), vol.All([vol.In(list(EXPOSURES))], vol.Length(max=len(EXPOSURES)))
        ),
        vol.Optional("adaptive_comfort_surface_sensor"): str,
        vol.Optional("residual_control_enabled"): bool,
        vol.Optional("humidity_comfort_enabled"): bool,
        vol.Optional("humidity_target"): vol.All(_FLOAT, vol.Range(min=30, max=80)),
        vol.Optional("humidity_tolerance"): vol.All(_FLOAT, vol.Range(min=0, max=20)),
        vol.Optional("humidity_priority"): vol.In(["energy", "balanced", "comfort"]),
        vol.Optional("humidity_season_targets"): {
            vol.In(["winter", "spring", "summer", "autumn"]): vol.Any(None, vol.All(_FLOAT, vol.Range(min=30, max=80)))
        },
        vol.Optional("active_profile"): vol.In(["", "work", "sleep", "guests", "away"]),
        vol.Optional("comfort_profiles"): {vol.In(["work", "sleep", "guests", "away"]): _COMFORT_PROFILE_SCHEMA},
        vol.Optional("anomaly_detection_enabled"): bool,
        vol.Optional("anomaly_max_run_minutes"): vol.All(vol.Coerce(int), vol.Range(min=30, max=1440)),
        vol.Optional("anomaly_target_error_c"): vol.All(_FLOAT, vol.Range(min=0.5, max=10)),
        vol.Optional("cold_alert_temperature"): vol.All(_FLOAT, vol.Range(min=0, max=25)),
        vol.Optional("cold_alert_minutes"): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
    }
)
@websocket_api.async_response
async def websocket_save_room(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Create or update a room configuration."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]

    # Build config dict from optional fields present in the message
    config: dict = {}
    for key in _ROOM_SAVE_FIELDS:
        if key in msg:
            config[key] = msg[key]

    # Legacy aliases (old frontends, scripts): canonical fields win when both are sent.
    for alias, canonical in (("comfort_temp", "comfort_heat"), ("eco_temp", "eco_heat")):
        if alias in config:
            config.setdefault(canonical, config.pop(alias))

    # Reject RoomMind's own entities to prevent self-assignment (#86)
    own_prefix = f"{DOMAIN}_"
    err = _validate_no_own_entities(config, own_prefix)
    if err:
        connection.send_error(msg["id"], "invalid_entity", err)
        return
    # Reject duplicate entity_ids in devices[]
    err = _validate_no_duplicate_devices(config)
    if err:
        connection.send_error(msg["id"], "duplicate_entity", err)
        return
    existing_room = store.get_room(area_id)
    # The id also names the room's history files: a new room needs a plain one
    if existing_room is None and not is_safe_area_id(area_id):
        connection.send_error(msg["id"], "invalid_format", f"Invalid room id '{area_id}'")
        return
    # A new room is checked as it will be created, creation defaults included.
    effective_room = existing_room if existing_room is not None else store._create_room(area_id, config)
    for heat_key, cool_key in _HEAT_COOL_PAIRS:
        if existing_room is not None and heat_key not in config and cool_key not in config:
            continue
        heat = config.get(heat_key, effective_room.get(heat_key))
        cool = config.get(cool_key, effective_room.get(cool_key))
        if heat is not None and cool is not None and cool < heat:
            connection.send_error(msg["id"], "invalid", f"{cool_key} must be >= {heat_key}")
            return
    if "comfort_profiles" in config:
        # Partial profiles are merged over the built-in ones at runtime.
        for profile_id, profile in profile_targets({"comfort_profiles": config["comfort_profiles"]}).items():
            if profile.get("cool_target", math.inf) < profile.get("heat_target", -math.inf):
                connection.send_error(
                    msg["id"], "invalid", f"comfort_profiles.{profile_id}: cool_target must be >= heat_target"
                )
                return

    if ("thermostats" in config or "acs" in config) and "devices" not in config:
        _LOGGER.warning(
            "Room save for '%s' uses legacy thermostats/acs fields without devices. "
            "This is deprecated and will be removed in a future version.",
            area_id,
        )

    coordinator = _get_coordinator(hass)
    async with coordinator._dehumidifier_manager.lock if coordinator else nullcontext():
        existing = store.get_room(area_id) or {}
        err = _validate_dehumidifier(hass, area_id, {**existing, **config}, store.get_rooms())
        if err:
            connection.send_error(msg["id"], "invalid_dehumidifier", err)
            return
        coordinator = _get_coordinator(hass)
        old_device = existing.get("dehumidifier")
        if old_device and "dehumidifier" in config and coordinator:
            try:
                await coordinator._dehumidifier_manager.release(
                    old_device,
                    config["dehumidifier"],
                    store.get_settings().get("climate_control_active", True)
                    and existing.get("climate_control_enabled", True),
                )
            except Exception:
                _LOGGER.exception("Failed to release dehumidifier before saving room '%s'", area_id)
                connection.send_error(msg["id"], "device_error", "Could not stop the previous dehumidifier")
                return
        # Checked right before the save, with no await in between: a room deleted meanwhile
        # is not created again from a card's stale view
        if msg.get("update_only") and store.get_room(area_id) is None:
            connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
            return
        old_valves = get_valve_entities((store.get_room(area_id) or {}).get("devices", []))
        room = await store.async_save_room(area_id, config)
        await _async_release_dropped_valves(hass, area_id, old_valves, get_valve_entities(room.get("devices", [])))

    # Notify coordinator to create/update sensor entities for the room
    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_room_added(room)

    connection.send_result(msg["id"], {"room": room})


# ---------------------------------------------------------------------------
# Delete room
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/rooms/delete",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_delete_room(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Delete a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]

    coordinator = _get_coordinator(hass)
    async with coordinator._dehumidifier_manager.lock if coordinator else nullcontext():
        existing = store.get_room(area_id) or {}
        coordinator = _get_coordinator(hass)
        if existing.get("dehumidifier") and coordinator:
            try:
                await coordinator._dehumidifier_manager.release(
                    existing["dehumidifier"],
                    None,
                    store.get_settings().get("climate_control_active", True)
                    and existing.get("climate_control_enabled", True),
                )
            except Exception:
                _LOGGER.exception("Failed to release dehumidifier before deleting room '%s'", area_id)
                connection.send_error(msg["id"], "device_error", "Could not stop the dehumidifier")
                return
        if existing and coordinator:
            # The next cycle switches the room's climate devices off (not now: a cycle in
            # flight could still send the room's last command after it).
            coordinator.note_room_deleted(area_id, existing)
            # Kept across a restart before the next cycle switches the devices off
            await coordinator.async_save_pending_shutdowns()
        try:
            await store.async_delete_room(area_id)
        except KeyError:
            connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
            return

    # Notify coordinator to remove sensor entities for the deleted room
    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_room_removed(area_id)

    connection.send_result(msg["id"], {"success": True})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "roommind/dehumidifier/adopt", vol.Required("entity_id"): str})
@websocket_api.async_response
async def websocket_dehumidifier_adopt(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Let RoomMind control a dehumidifier that is already running manually."""
    coordinator = _get_coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_ready", "RoomMind is not ready")
        return
    async with coordinator._dehumidifier_manager.lock:
        adopted = coordinator._dehumidifier_manager.adopt(msg["entity_id"])
    if not adopted:
        connection.send_error(msg["id"], "not_manual", "The dehumidifier is not running in manual control")
        return
    await coordinator.async_request_refresh()
    connection.send_result(msg["id"], {"success": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/dehumidifier/laundry",
        vol.Required("entity_id"): str,
        vol.Required("action"): vol.In(("start", "stop")),
        # start: run length, or what to add to a running laundry; missing = the device's default
        vol.Optional("minutes"): vol.All(vol.Coerce(float), vol.Range(min=1, max=1440)),
    }
)
@websocket_api.async_response
async def websocket_dehumidifier_laundry(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Start, extend or stop a dehumidifier's laundry run."""
    coordinator = _get_coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_ready", "RoomMind is not ready")
        return
    try:
        if msg["action"] == "start":
            result = await coordinator.async_start_laundry(msg["entity_id"], msg.get("minutes"))
        else:
            result = await coordinator.async_stop_laundry(msg["entity_id"])
    except ServiceValidationError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    connection.send_result(msg["id"], result)


# ---------------------------------------------------------------------------
# Set override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/override/set",
        vol.Required("area_id"): str,
        vol.Required("override_type"): vol.In(OVERRIDE_TYPES),
        vol.Optional("heat"): _TEMP_C,
        vol.Optional("cool"): _TEMP_C,
        vol.Optional("duration"): vol.All(_FLOAT, vol.Range(min=0)),  # hours (omit or 0 for permanent)
    }
)
@websocket_api.async_response
async def websocket_override_set(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Set a temporary override for a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    override_type = msg["override_type"]
    duration_hours = msg.get("duration")

    room = store.get_room(area_id)
    if room is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    climate_mode = room.get("climate_mode", "auto")

    if override_type == "boost":
        heat = room.get("comfort_heat", DEFAULT_COMFORT_HEAT)
        cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
    elif override_type == "eco":
        heat = room.get("eco_heat", DEFAULT_ECO_HEAT)
        cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    else:  # custom
        heat = msg.get("heat")
        cool = msg.get("cool")
        if heat is None and cool is None:
            connection.send_error(msg["id"], "invalid", "Custom override requires heat and/or cool")
            return

    if climate_mode == "heat_only":
        cool = None
    elif climate_mode == "cool_only":
        heat = None

    if heat is not None and cool is not None and cool < heat:
        connection.send_error(msg["id"], "invalid", "Cooling target must be >= heating target")
        return

    override_until = (time.time() + duration_hours * 3600) if duration_hours else None

    await store.async_update_room(
        area_id,
        {
            "override_heat": heat,
            "override_cool": cool,
            "override_until": override_until,
            "override_type": override_type,
        },
    )

    coordinator = _get_coordinator(hass)
    if coordinator:
        coordinator.prioritize_manual_request(area_id)
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Clear override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/override/clear",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_override_clear(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Clear an active override for a room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]

    room = store.get_room(area_id)
    if room is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    await store.async_update_room(
        area_id,
        {
            "override_heat": None,
            "override_cool": None,
            "override_until": None,
            "override_type": None,
        },
    )

    coordinator = _get_coordinator(hass)
    if coordinator:
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Get settings
# ---------------------------------------------------------------------------


@websocket_api.websocket_command({vol.Required("type"): "roommind/settings/get"})
@websocket_api.async_response
async def websocket_get_settings(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return global settings."""
    store = hass.data[DOMAIN]["store"]
    connection.send_result(msg["id"], {"settings": store.get_settings()})


# ---------------------------------------------------------------------------
# Save settings
# ---------------------------------------------------------------------------


# Accept the scalar form emitted by legacy/cached frontends, but always return
# the canonical list[str] representation to the handler and storage layer.
def _normalize_hydraulic_bypass_entities(value: object) -> list[str]:
    """Normalize a legacy scalar bypass entity while rejecting invalid values."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(entity_id, str) for entity_id in value):
        return value
    raise vol.Invalid("expected a string or list of strings")


# Schema is kept as a named value so its websocket compatibility contract is
# tested directly. Storage remains canonical list[str].
SETTINGS_SAVE_SCHEMA = {
    vol.Required("type"): "roommind/settings/save",
    vol.Optional("outdoor_temp_sensor"): str,
    vol.Optional("outdoor_humidity_sensor"): str,
    vol.Optional("outdoor_cooling_min"): vol.All(_FLOAT, vol.Range(min=-30, max=50)),
    vol.Optional("outdoor_heating_max"): vol.All(_FLOAT, vol.Range(min=-30, max=50)),
    # Legacy keys accepted for old frontends and ignored (not in _SETTINGS_SAVE_FIELDS).
    vol.Optional("control_mode"): vol.In(["mpc", "bangbang"]),
    vol.Optional("comfort_weight"): vol.All(_FLOAT, vol.Range(min=0, max=100)),  # percent
    vol.Optional("weather_entity"): str,
    vol.Optional("outdoor_unavailable_notify"): bool,
    vol.Optional("climate_control_active"): bool,
    vol.Optional("temperature_rounding_mode"): vol.In(["nearest", "down", "up"]),
    vol.Optional("learning_disabled_rooms"): [str],
    vol.Optional("hidden_rooms"): [str],
    vol.Optional("prediction_enabled"): bool,
    vol.Optional("vacation_temp"): _TEMP_C,
    vol.Optional("vacation_cool"): vol.Any(None, _TEMP_C),  # None: each room's eco cooling
    vol.Optional("vacation_cooling_enabled"): bool,
    vol.Optional("vacation_mold_boost"): vol.All(_FLOAT, vol.Range(min=0, max=3)),
    vol.Optional("vacation_until"): vol.Any(None, vol.All(_FLOAT, vol.Range(min=0))),
    vol.Optional("presence_enabled"): bool,
    vol.Optional("presence_persons"): [str],
    vol.Optional("presence_away_action"): vol.In(["eco", "off"]),
    vol.Optional("presence_clears_override"): bool,
    vol.Optional("pet_comfort_enabled"): bool,
    vol.Optional("pet_presence_mode"): vol.In(["always", "entities", "manual"]),
    vol.Optional("pet_presence_entities"): [
        {
            vol.Required("entity_id"): cv.entity_id,
            vol.Optional("states", default=list): [vol.All(str, vol.Length(min=1, max=64))],
        }
    ],
    vol.Optional("pet_presence_fallback"): vol.In(["present", "last_known"]),
    vol.Optional("pet_presence_max_age_hours"): vol.All(_FLOAT, vol.Range(min=0, max=720)),
    vol.Optional("pet_manual_present"): bool,
    vol.Optional("pet_away_delay_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
    vol.Optional("pet_comfort_heat"): _TEMP_C,
    vol.Optional("pet_comfort_cool"): vol.Any(None, _TEMP_C),
    vol.Optional("pet_night_behavior"): vol.In(["keep", "schedule", "night_target"]),
    vol.Optional("pet_night_heat"): vol.Any(None, _TEMP_C),
    vol.Optional("pet_vacation_behavior"): vol.In(["follow", "home", "away"]),
    vol.Optional("expected_return_entity"): vol.Any("", cv.entity_domain(["input_datetime", "sensor"])),
    vol.Optional("pet_notifications_enabled"): bool,
    vol.Optional("pet_alert_minutes"): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
    vol.Optional("pet_alert_deviation"): vol.All(_FLOAT, vol.Range(min=0.5, max=10)),
    vol.Optional("pet_max_temperature"): vol.Any(None, _TEMP_C),
    vol.Optional("schedule_off_action"): vol.In(["eco", "off"]),
    vol.Optional("valve_protection_enabled"): bool,
    vol.Optional("ac_head_offset_enabled"): bool,
    vol.Optional("valve_protection_interval_days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=90)),
    vol.Optional("mold_detection_enabled"): bool,
    vol.Optional("mold_humidity_threshold"): vol.All(_FLOAT, vol.Range(min=50, max=90)),
    vol.Optional("mold_sustained_minutes"): vol.All(vol.Coerce(int), vol.Range(min=5, max=120)),
    vol.Optional("mold_notification_cooldown"): vol.All(vol.Coerce(int), vol.Range(min=10, max=1440)),
    vol.Optional("mold_notifications_enabled"): bool,
    vol.Optional("mold_notification_targets"): [
        {
            vol.Required("entity_id"): str,
            vol.Optional("person_entity", default=""): str,
            vol.Optional("notify_when", default="always"): vol.In(["always", "home_only"]),
        }
    ],
    vol.Optional("mold_prevention_enabled"): bool,
    vol.Optional("mold_prevention_sustained_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=120)),
    vol.Optional("mold_prevention_intensity"): vol.In(["light", "medium", "strong"]),
    vol.Optional("mold_prevention_dehumidification_enabled"): bool,
    vol.Optional("mold_prevention_dry_min_temperature"): vol.All(_FLOAT, vol.Range(min=15, max=30)),
    vol.Optional("mold_night_start_rh"): vol.All(_FLOAT, vol.Range(min=60, max=90)),
    vol.Optional("mold_night_hysteresis"): vol.All(_FLOAT, vol.Range(min=1, max=15)),
    vol.Optional("mold_prevention_reheat_enabled"): bool,
    vol.Optional("mold_prevention_notify_enabled"): bool,
    vol.Optional("mold_prevention_notify_targets"): [
        {
            vol.Required("entity_id"): str,
            vol.Optional("person_entity", default=""): str,
            vol.Optional("notify_when", default="always"): vol.In(["always", "home_only"]),
        }
    ],
    vol.Optional("window_open_notification_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
    vol.Optional("room_order"): [str],
    vol.Optional("group_by_floor"): bool,
    vol.Optional("compressor_groups"): [
        {
            vol.Required("id"): str,
            vol.Required("name"): str,
            vol.Required("members"): vol.All([str], vol.Length(min=1)),
            vol.Optional("min_run_minutes", default=DEFAULT_COMPRESSOR_MIN_RUN_MINUTES): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=60)
            ),
            vol.Optional("min_off_minutes", default=DEFAULT_COMPRESSOR_MIN_OFF_MINUTES): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=30)
            ),
            vol.Optional("start_margin", default=BANGBANG_HEAT_HYSTERESIS): vol.All(
                _FLOAT, vol.Range(min=BANGBANG_HEAT_HYSTERESIS, max=2)
            ),
            vol.Optional("modulate_minutes", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=120)),
            vol.Optional("max_power_watts", default=0): vol.All(_FLOAT, vol.Range(min=0, max=20000)),
            vol.Optional("max_active_members", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=10)),
            vol.Optional("master_entity", default=""): str,
            vol.Optional("conflict_resolution", default=DEFAULT_CONFLICT_RESOLUTION): vol.In(CONFLICT_RESOLUTIONS),
            vol.Optional("action_script", default=""): str,
            vol.Optional("enforce_uniform_mode", default=False): bool,
        }
    ],
    vol.Optional("heat_source_outdoor_hysteresis"): vol.All(_FLOAT, vol.Range(min=HEAT_SOURCE_HYSTERESIS, max=5)),
    vol.Optional("heat_source_min_switch_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=240)),
    vol.Optional("power_wait_radiator_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=240)),
    vol.Optional("power_overload_shedding"): bool,
    vol.Optional("heat_source_choice_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=10080)),
    vol.Optional("boiler_entity"): str,
    vol.Optional("boiler_control_type"): vol.In(["climate", "switch"]),
    vol.Optional("boiler_startup_delay_seconds"): vol.All(_FLOAT, vol.Range(min=0, max=3600)),
    vol.Optional("boiler_shutdown_delay_seconds"): vol.All(_FLOAT, vol.Range(min=0, max=3600)),
    vol.Optional("hydraulic_bypass_entities"): _normalize_hydraulic_bypass_entities,
    vol.Optional("hydraulic_bypass_open_temperature"): vol.All(_FLOAT, vol.Range(min=5, max=50)),
    vol.Optional("hydraulic_bypass_child_lock"): bool,
    vol.Optional("boiler_min_demand_rooms"): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
    vol.Optional("boiler_min_open_valves"): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
    vol.Optional("boiler_min_radiator_watts"): vol.All(_FLOAT, vol.Range(min=0, max=100000)),
    vol.Optional("boiler_demand_unit"): vol.In(["valves", "rooms"]),
    vol.Optional("boiler_min_run_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=120)),
    vol.Optional("boiler_min_off_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=120)),
    vol.Optional("boiler_fault_retry_minutes"): vol.All(_FLOAT, vol.Range(min=1, max=240)),
    vol.Optional("boiler_max_wait_minutes"): vol.All(_FLOAT, vol.Range(min=0, max=1440)),
    vol.Optional("boiler_alert_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
    vol.Optional("power_budget_enabled"): bool,
    vol.Optional("power_sensor"): str,
    vol.Optional("power_sensor_mode"): vol.In(["available", "consumption"]),
    vol.Optional("power_budget_max_watts"): vol.All(_FLOAT, vol.Range(min=0, max=100000)),
    vol.Optional("power_budget_reserve_watts"): vol.All(_FLOAT, vol.Range(min=0, max=100000)),
    vol.Optional("power_budget_unavailable_behavior"): vol.In(["boiler", "allow"]),
    vol.Optional("energy_price_per_kwh"): vol.All(_FLOAT, vol.Range(min=0, max=100)),
    vol.Optional("gas_price_per_m3"): vol.All(_FLOAT, vol.Range(min=0, max=100)),
    vol.Optional("gas_kwh_per_m3"): vol.All(_FLOAT, vol.Range(min=1, max=50)),
    vol.Optional("boiler_efficiency_percent"): vol.All(_FLOAT, vol.Range(min=0, max=110)),
    vol.Optional("heat_pump_cop_warm"): vol.All(_FLOAT, vol.Range(min=0, max=10)),
    vol.Optional("heat_pump_cop_cold"): vol.All(_FLOAT, vol.Range(min=0, max=10)),
    vol.Optional("adaptive_comfort_enabled"): bool,
    vol.Optional("adaptive_comfort_max_offset"): _COMFORT_OFFSET,
    vol.Optional("adaptive_comfort_solar_enabled"): bool,
    vol.Optional("adaptive_comfort_radiant_enabled"): bool,
    vol.Optional("adaptive_comfort_forecast_enabled"): bool,
    vol.Optional("adaptive_comfort_cloud_sensor"): str,
    vol.Optional("adaptive_comfort_irradiance_sensor"): str,
    vol.Optional("adaptive_comfort_smoothing_minutes"): vol.All(vol.Coerce(int), vol.Range(min=5, max=240)),
    vol.Optional("adaptive_comfort_deadband"): vol.All(_FLOAT, vol.Range(min=0.1, max=0.5)),
    vol.Optional("adaptive_comfort_rate"): vol.All(_FLOAT, vol.Range(min=0.1, max=3)),
}


@websocket_api.require_admin
@websocket_api.websocket_command(SETTINGS_SAVE_SCHEMA)
@websocket_api.async_response
async def websocket_save_settings(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Save global settings (partial merge)."""
    store = hass.data[DOMAIN]["store"]
    changes: dict = {}
    for key in _SETTINGS_SAVE_FIELDS:
        if key in msg:
            changes[key] = msg[key]

    # Handlers are also called directly by deterministic tests and extension
    # code, bypassing Home Assistant's decorator schema. Keep their persisted
    # representation canonical as well.
    if "hydraulic_bypass_entities" in changes:
        changes["hydraulic_bypass_entities"] = _normalize_hydraulic_bypass_entities(
            changes["hydraulic_bypass_entities"]
        )

    # Validate compressor groups
    groups = changes.get("compressor_groups")
    if groups:
        group_ids = [g.get("id", "") for g in groups]
        if len(group_ids) != len(set(group_ids)):
            connection.send_error(
                msg["id"],
                "duplicate_group_id",
                "Compressor group IDs must be unique",
            )
            return
        all_members: list[str] = []
        for g in groups:
            for eid in g.get("members", []):
                if not eid.startswith("climate."):
                    connection.send_error(
                        msg["id"],
                        "invalid_member",
                        f"Compressor group member '{eid}' is not a climate entity",
                    )
                    return
            all_members.extend(g.get("members", []))
        if len(all_members) != len(set(all_members)):
            connection.send_error(
                msg["id"],
                "duplicate_member",
                "A climate entity cannot be in multiple compressor groups",
            )
            return

        # Validate master_entity and action_script fields
        all_masters: list[str] = []
        for g in groups:
            master = g.get("master_entity", "")
            if master:
                if not master.startswith("climate."):
                    connection.send_error(
                        msg["id"],
                        "invalid_master_entity",
                        f"Master entity '{master}' must be a climate entity",
                    )
                    return
                if master in g.get("members", []):
                    connection.send_error(
                        msg["id"],
                        "master_in_members",
                        f"Master entity '{master}' cannot also be a group member",
                    )
                    return
                if master in all_members:
                    connection.send_error(
                        msg["id"],
                        "master_is_other_member",
                        f"Master entity '{master}' is a member of another group",
                    )
                    return
                all_masters.append(master)
            script = g.get("action_script", "")
            if script and not script.startswith("script."):
                connection.send_error(
                    msg["id"],
                    "invalid_action_script",
                    f"Action script '{script}' must be a script entity",
                )
                return
        if len(all_masters) != len(set(all_masters)):
            connection.send_error(
                msg["id"],
                "duplicate_master",
                "A master entity cannot be assigned to multiple groups",
            )
            return

    settings = await store.async_save_settings(changes)
    connection.send_result(msg["id"], {"settings": settings})
    coordinator = _get_coordinator(hass)
    pets_changed = any(key.startswith("pet_") for key in changes)
    if pets_changed and coordinator:
        coordinator.async_sync_pet_entities()
    if coordinator and ("climate_control_active" in changes or pets_changed):
        # Stop or resume control now, which also updates switch.roommind_climate_control (#291).
        await coordinator.async_request_refresh()


# ---------------------------------------------------------------------------
# Target temperature forecast (for analytics chart)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Get analytics data
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/analytics/get",
        vol.Required("area_id"): str,
        vol.Optional("range"): vol.In(["12h", "24h", "2d", "7d", "14d", "30d", "90d"]),
        vol.Optional("start_ts"): _FLOAT,
        vol.Optional("end_ts"): _FLOAT,
    }
)
@websocket_api.async_response
async def websocket_get_analytics(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return analytics data for a room."""
    store = hass.data[DOMAIN]["store"]
    if store.get_room(msg["area_id"]) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{msg['area_id']}' not found")
        return
    coordinator = _get_coordinator(hass)
    result = await build_analytics_data(
        hass,
        msg["area_id"],
        msg.get("range", "12h"),
        store,
        coordinator,
        custom_start=msg.get("start_ts"),
        custom_end=msg.get("end_ts"),
    )
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/analytics/compare",
        vol.Optional("start_ts"): _FLOAT,
        vol.Optional("end_ts"): _FLOAT,
    }
)
@websocket_api.async_response
async def websocket_get_analytics_comparison(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return comparative energy analytics for all configured rooms."""
    store = hass.data[DOMAIN]["store"]
    connection.send_result(
        msg["id"],
        await build_comparison_data(
            hass,
            store,
            _get_coordinator(hass),
            custom_start=msg.get("start_ts"),
            custom_end=msg.get("end_ts"),
        ),
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/statistics/get",
        vol.Optional("days", default=7): vol.In([7, 14, 30, 90]),
        vol.Optional("timeline_day"): str,
    }
)
@websocket_api.async_response
async def websocket_get_statistics(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Return the heating statistics of the whole home."""
    coordinator = _get_coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_ready", "RoomMind is not loaded")
        return
    store = hass.data[DOMAIN]["store"]
    settings = store.get_settings()
    stats = coordinator._heating_stats
    checks = stats.data["checks"]
    boiler = settings.get("boiler_entity") or ""
    report = await hass.async_add_executor_job(
        partial(
            build_report,
            stats.to_dict(),
            groups=settings.get("compressor_groups", []),
            acs=sorted({eid for room in store.get_rooms().values() for eid in get_ac_eids(room.get("devices", []))}),
            boiler=boiler,
            price=max(0.0, float(settings.get("energy_price_per_kwh", 0) or 0)),
            now=dt_util.now(),
            days=msg["days"],
            timeline_day=msg.get("timeline_day"),
        )
    )
    report["boiler_entity"] = boiler
    report["costs"] = compare_costs(settings, coordinator.outdoor_temp_effective)
    report["outdoor_check"] = {
        "suspect": stats.outdoor_suspect,
        "suspicious": sum(flag for _, flag in checks),
        "total": len(checks),
        "entity_id": settings.get("outdoor_temp_sensor") or "",
    }
    connection.send_result(msg["id"], report)


# ---------------------------------------------------------------------------
# Reset thermal model (per room)
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/thermal/reset",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_thermal_reset(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Reset thermal model and history for a single room."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    if store.get_room(area_id) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return
    coordinator = _get_coordinator(hass)

    # Clear learned model and residual heat tracking
    if coordinator:
        coordinator.reset_thermal_room(area_id)

    # Clear persisted thermal data
    await store.async_clear_thermal_data_room(area_id)

    # Clear history CSV files
    if coordinator and coordinator.history_store:
        await hass.async_add_executor_job(coordinator.history_store.remove_room, area_id)

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Reset thermal model (all rooms)
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "roommind/thermal/reset_all"})
@websocket_api.async_response
async def websocket_thermal_reset_all(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Reset thermal model and history for all rooms."""
    store = hass.data[DOMAIN]["store"]
    coordinator = _get_coordinator(hass)

    # Clear all learned models — replace entire manager for clean state
    room_ids: list[str] = []
    if coordinator:
        # Configured rooms too: a room whose stored model was discarded at load still has history
        room_ids = list(dict.fromkeys([*coordinator.reset_thermal_all(), *store.get_rooms()]))

    # Clear persisted thermal data
    await store.async_clear_all_thermal_data()

    # Clear history CSV files for all rooms
    if coordinator and coordinator.history_store:
        for area_id in room_ids:
            await hass.async_add_executor_job(coordinator.history_store.remove_room, area_id)

    connection.send_result(msg["id"], {"success": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/model/boost_learning",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_boost_learning(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Boost EKF covariance for a room to accelerate re-learning."""
    store = hass.data[DOMAIN]["store"]
    coordinator = _get_coordinator(hass)
    area_id = msg["area_id"]

    if not coordinator:
        connection.send_error(msg["id"], "no_coordinator", "Coordinator not ready")
        return

    n_obs = coordinator.boost_learning(area_id)

    # The boosted model and its cooldown anchor reach disk in one write
    boost_applied = dict(store.get_settings().get("boost_applied_at", {}))
    boost_applied[area_id] = n_obs
    await coordinator.async_save_model({"boost_applied_at": boost_applied})

    connection.send_result(msg["id"], {"success": True, "n_observations": n_obs})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/model/reset_source",
        vol.Required("area_id"): str,
        vol.Required("source"): vol.In(("radiators", "ac")),
    }
)
@websocket_api.async_response
async def websocket_reset_source(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Forget one heat source's learned rate in a room; the rest of its model stays (P1)."""
    coordinator = _get_coordinator(hass)
    if not coordinator:
        connection.send_error(msg["id"], "no_coordinator", "Coordinator not ready")
        return
    if not coordinator.reset_heat_source_response(msg["area_id"], msg["source"]):
        connection.send_error(msg["id"], "not_found", "The room has no learned model yet")
        return
    await coordinator.async_save_model()  # a restart must not bring the old rate back
    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "roommind/diagnostics/get"})
@websocket_api.async_response
async def websocket_get_diagnostics(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
) -> None:
    """Return full integration diagnostics via WebSocket."""
    from .diagnostics import async_get_config_entry_diagnostics

    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_found", "No config entry found")
        return
    result = await async_get_config_entry_diagnostics(hass, entries[0])
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/control/preview",
        vol.Optional("mode", default="cooling"): vol.In(["heating", "cooling", "dry"]),
    }
)
@websocket_api.async_response
async def websocket_control_preview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
) -> None:
    """Preview current safety admission without sending climate commands."""
    from .services.control_preview import build_control_preview

    coordinator = _get_coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "unavailable", "RoomMind coordinator unavailable")
        return
    store = hass.data[DOMAIN]["store"]
    result = build_control_preview(
        hass, store.get_settings(), store.get_rooms(), coordinator, msg.get("mode", "cooling")
    )
    connection.send_result(msg["id"], result)


# ---------------------------------------------------------------------------
# Clear cover user override
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/covers/clear_override",
        vol.Required("area_id"): str,
    }
)
@websocket_api.async_response
async def websocket_covers_clear_override(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Clear a user cover override so automatic cover control resumes."""
    store = hass.data[DOMAIN]["store"]
    area_id = msg["area_id"]
    if store.get_room(area_id) is None:
        connection.send_error(msg["id"], "not_found", f"Room '{area_id}' not found")
        return

    coordinator = _get_coordinator(hass)
    if coordinator:
        coordinator.clear_cover_override(area_id)
        await coordinator.async_request_refresh()

    connection.send_result(msg["id"], {"success": True})


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "roommind/heat_source/set",
        vol.Required("mode"): vol.In([*HEAT_SOURCE_MODES, FOLLOW_HOUSE]),
        vol.Optional("area_id"): str,
        vol.Optional("minutes"): vol.All(_FLOAT, vol.Range(min=0, max=10080)),
    }
)
@websocket_api.async_response
async def websocket_set_heat_source(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict,
) -> None:
    """Set a person's heat source choice for the house or one room."""
    coordinator = _get_coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_ready", "RoomMind is not loaded")
        return
    try:
        entry = await coordinator.async_set_heat_source(msg["mode"], msg.get("area_id"), msg.get("minutes"))
    except ServiceValidationError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], entry)


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register all RoomMind WebSocket commands."""
    websocket_api.async_register_command(hass, websocket_list_rooms)
    websocket_api.async_register_command(hass, websocket_set_heat_source)
    websocket_api.async_register_command(hass, websocket_save_room)
    websocket_api.async_register_command(hass, websocket_delete_room)
    websocket_api.async_register_command(hass, websocket_dehumidifier_adopt)
    websocket_api.async_register_command(hass, websocket_dehumidifier_laundry)
    websocket_api.async_register_command(hass, websocket_override_set)
    websocket_api.async_register_command(hass, websocket_override_clear)
    websocket_api.async_register_command(hass, websocket_get_settings)
    websocket_api.async_register_command(hass, websocket_save_settings)
    websocket_api.async_register_command(hass, websocket_get_analytics)
    websocket_api.async_register_command(hass, websocket_get_analytics_comparison)
    websocket_api.async_register_command(hass, websocket_get_statistics)
    websocket_api.async_register_command(hass, websocket_thermal_reset)
    websocket_api.async_register_command(hass, websocket_thermal_reset_all)
    websocket_api.async_register_command(hass, websocket_boost_learning)
    websocket_api.async_register_command(hass, websocket_reset_source)
    websocket_api.async_register_command(hass, websocket_get_diagnostics)
    websocket_api.async_register_command(hass, websocket_control_preview)
    websocket_api.async_register_command(hass, websocket_covers_clear_override)
