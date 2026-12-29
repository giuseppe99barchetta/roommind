"""DataUpdateCoordinator for RoomMind."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.components.persistent_notification import async_create as async_create_notification
from homeassistant.components.persistent_notification import async_dismiss as async_dismiss_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    AC_COOLING_BOOST_TARGET,
    AC_HEATING_BOOST_TARGET,
    BANGBANG_HEAT_HYSTERESIS,
    CAPACITY_AGING_STEP_MINUTES,
    CAPACITY_PRIORITY_TIERS,
    CAPACITY_TIER_MAX,
    CAPACITY_WAIT_GRACE_MINUTES,
    CLAIM_SETTLE_SECONDS,
    CLIMATE_MODE_COOL_ONLY,
    CLIMATE_MODE_HEAT_ONLY,
    COMFORT_SENSOR_STALE_MINUTES,
    COMPRESSOR_STATE_SETTLE_SECONDS,
    DEFAULT_ADAPTIVE_COMFORT_MAX_OFFSET,
    DEFAULT_BOILER_ALERT_MINUTES,
    DEFAULT_CO2_THRESHOLD,
    DEFAULT_COLD_ALERT_MINUTES,
    DEFAULT_COLD_ALERT_TEMPERATURE,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_COMFORT_WEIGHT,
    DEFAULT_COMPRESSOR_MIN_OFF_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR,
    DEFAULT_HEAT_SOURCE_MIN_DWELL_MINUTES,
    DEFAULT_HEAT_SOURCE_MIN_SWITCH_MINUTES,
    DEFAULT_MOLD_F_RSI,
    DEFAULT_MOLD_PREVENTION_DRY_MIN_TEMPERATURE,
    DEFAULT_OUTDOOR_COOLING_MIN,
    DEFAULT_OUTDOOR_HEATING_MAX,
    DEFAULT_PET_ALERT_DEVIATION,
    DEFAULT_PET_ALERT_MINUTES,
    DOMAIN,
    HEAD_OFFSET_RUNNING_W,
    HEAT_SOURCE_HYSTERESIS,
    HEATING_BOOST_TARGET,
    HEATING_SYSTEM_RADIATOR,
    HISTORY_ROTATE_CYCLES,
    HISTORY_WRITE_CYCLES,
    HOLD_RECOVERY_SECONDS,
    HOLD_STOP_MAX_ATTEMPTS,
    HOLD_STOP_RETRY_SECONDS,
    HOLD_STOP_TIMEOUT_SECONDS,
    JOIN_FALLBACK_FRACTION,
    JOIN_MIN_W,
    MANUAL_START_SECONDS,
    MAX_PREDICTION_DELTA,
    MAX_SENSOR_STALENESS,
    MAX_TARGET_TEMP,
    MIN_TARGET_TEMP,
    MODE_COOLING,
    MODE_HEATING,
    MODE_IDLE,
    MOLD_BOOTSTRAP_LOOKBACK_SECONDS,
    MOLD_EXPOSURE_DAYS,
    MOLD_EXPOSURE_HIGH_HOURS,
    MOLD_EXPOSURE_REFRESH_SECONDS,
    MOLD_PREVENTION_DRY_STOP_TEMPERATURE,
    MOLD_PREVENTION_MAX_RUN_MINUTES,
    MOLD_PREVENTION_RETRY_MINUTES,
    OUTDOOR_COOLING_HARD_MIN,
    OUTDOOR_GATE_HYSTERESIS,
    OUTDOOR_GATE_RESCUE_DELTA,
    OUTDOOR_UNAVAILABLE_NOTIFICATION_ID,
    OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES,
    OVERLOAD_HOLD_SECONDS,
    SCHEDULE_STATE_ON,
    SENSOR_STALE_REPAIR_DELAY,
    SETTLED_RUN_SECONDS,
    SOURCE_RESPONSE_HOLD_MINUTES,
    SOURCE_RESPONSE_TARGET_MARGIN_K,
    START_POWER_MARGIN,
    STATISTICS_SAVE_SECONDS,
    TARGET_REASON_AWAY,
    TARGET_REASON_OVERRIDE,
    TARGET_REASON_PETS,
    TARGET_REASON_VACATION,
    THERMAL_SAVE_CYCLES,
    UPDATE_INTERVAL,
    VACATION_MOLD_BOOST_RH,
    VACATION_MOLD_BOOST_RH_PER_DEGREE,
    VACATION_MOLD_BOOST_SECONDS,
    VERSION,
    TargetTemps,
    build_override_live,
    is_override_active,
    is_override_suppressed,
    make_roommind_context,
)
from .control.adaptive_fan import (
    MANUAL_HOLD_SECONDS,
    MIN_CHANGE_SECONDS,
    HeatingTrend,
    choose_heating_fan_mode,
)
from .control.direct_valve import (
    BOILER_VALVE_FLOOR_PERCENT,
    async_release_orphaned_valves,
    async_release_valve,
    held_opening,
)
from .control.mpc_controller import (
    DEFAULT_OUTDOOR_TEMP_FALLBACK,
    HOLD_OVERSHOOT_MARGIN,
    MPCController,
    ac_boost_delta,
    async_idle_device,
    async_turn_off_climate,
    check_acs_can_heat,
    get_can_heat_cool,
    is_mpc_active,
)
from .control.residual_heat import residual_tau
from .control.solar import compute_q_solar_norm
from .control.thermal_model import RoomModelManager
from .managers.adaptive_comfort_manager import AdaptiveComfortManager, RoomComfort, comfort_history_sample
from .managers.air_quality_manager import AirQualityTracker, VentilationController
from .managers.boiler_manager import (
    DEFAULT_BOILER_MIN_RUN_MINUTES,
    SUPPORT_USABLE_STATES,
    BoilerManager,
    BoilerState,
    bypass_entities,
)
from .managers.cold_room_manager import COLD, ColdRoomManager
from .managers.compressor_group_manager import (
    CompressorGroupConfig,
    CompressorGroupManager,
    CompressorGroupState,
    resolve_master_action,
)
from .managers.cover_orchestrator import CoverOrchestrator, CoverResult
from .managers.dehumidifier_manager import DEFAULT_LAUNDRY_MINUTES, DehumidifierManager
from .managers.device_hold_manager import DeviceHoldManager
from .managers.ekf_training_manager import EkfTrainingManager
from .managers.energy_manager import EnergyManager
from .managers.head_offset_tracker import HeadOffsetTracker
from .managers.heat_source_orchestrator import (
    DeviceCommand,
    HeatSourcePlan,
    ac_can_heat,
    evaluate_heat_sources,
    evaluate_native_heat_sources,
)
from .managers.heating_stats import HeatingStats, RoomSample
from .managers.model_inputs import ModelInputs
from .managers.mold_manager import MoldManager
from .managers.occupancy_manager import OccupancyManager, PetPlan, pet_targets_of
from .managers.pending_shutdowns import PendingShutdowns
from .managers.power_budget_manager import PowerBudgetManager, read_loads
from .managers.recent_temps import RECENT_WINDOW_S, RecentTemps
from .managers.residual_heat_tracker import AfterglowReading, ResidualHeatLearner, ResidualHeatTracker
from .managers.room_climate import (
    async_apply_ac_auxiliary_mode,
    capped_fan_mode,
    fan_mode_to_physical,
)
from .managers.start_power_learner import StartPowerLearner
from .managers.valve_manager import ValveManager
from .managers.weather_manager import WeatherManager
from .managers.window_impact_manager import WindowImpactManager
from .managers.window_manager import WindowManager, track_dropouts
from .utils.area_utils import REST_SHUTDOWN_EXPIRED, REST_SWITCHED_OFF, has_area, rooms_with_area
from .utils.climate_commands import START_GATE, activated_since, async_climate_call, is_held, last_sent
from .utils.comfort_insights import (
    ComfortHistory,
    ComfortHistorySummary,
    active_profile,
    calculate_comfort_score,
    comfort_data_quality,
)
from .utils.device_utils import (
    DEVICE_TYPE_TRV,
    ac_is_in_mode,
    build_rooms_devices_map,
    configured_valves,
    get_ac_eids,
    get_all_entity_ids,
    get_direct_setpoint_eids,
    get_trv_eids,
    get_valve_entities,
    is_ac_type,
    is_compressor_active,
    room_contributes_to_group,
)
from .utils.device_utils import room_has_power_sensor as _room_has_power_sensor
from .utils.heat_source_choice import DEFAULT_MINUTES as HEAT_SOURCE_CHOICE_MINUTES
from .utils.heat_source_choice import FOLLOW_HOUSE, choose, effective_choice
from .utils.heat_source_choice import KEY as HEAT_SOURCE_CHOICE
from .utils.heat_source_choice import MODES as HEAT_SOURCE_MODES
from .utils.heat_source_strategy import AUTO as STRATEGY_AUTO
from .utils.heat_source_strategy import UNAVAILABLE_GRACE_SECONDS, StrategyPolicy, route
from .utils.heat_source_strategy import configured as configured_strategy
from .utils.heat_source_strategy import policy as strategy_policy
from .utils.history_store import HistoryStore
from .utils.humidity_targets import current_season, room_humidity_target
from .utils.mold_utils import absolute_humidity, airing_recommended, mold_exposure_hours
from .utils.night_mode import apply_night_targets, night_phase
from .utils.notification_utils import NotificationThrottler, async_send_mold_notification, dismiss_mold_notification
from .utils.privacy import all_occupancy_sensors, is_private_entity
from .utils.schedule_utils import resolve_schedule_index, vacation_targets
from .utils.sensor_utils import read_sensor_value
from .utils.temp_utils import celsius_delta_to_ha, celsius_to_ha_temp, ha_temp_to_celsius, ha_temp_unit_str

_LOGGER = logging.getLogger(__name__)

# A plan's active sources, as the per-source rates name them (P1)
_SOURCE_HINTS = {
    "primary": "radiators",
    "boiler": "radiators",
    "secondary": "ac",
    "heat_pump": "ac",
    "both": "both",
    "hybrid": "both",
}

# A support valve opens only this far below its room's limit (K), and its radiator stays warm this long after
SUPPORT_START_MARGIN = 0.5
SUPPORT_HEAT_SECONDS = 3600.0

# Why the boiler stays off, and why a support valve cannot help, as the alert says it (Italian, English)
_BOILER_ALERT_REASONS = {
    "not_enough_valves": ("non si aprono abbastanza valvole", "not enough valves can open"),
    "not_enough_power": ("i radiatori aperti hanno troppo poca potenza", "the open radiators take too little power"),
    "manual_off": ("la caldaia è stata spenta a mano", "the boiler was turned off by hand"),
    "quorum": ("troppo poche richieste per accenderla", "too few requests to start it"),
    "fault": ("avvio non riuscito", "the start failed"),
    "min_off": ("pausa minima tra due accensioni", "minimum pause between two runs"),
}
_SUPPORT_REASONS = {
    "room_off": ("stanza spenta", "room off"),
    "window_open": ("finestra aperta", "window open"),
    "no_temperature": ("temperatura mancante", "no temperature"),
    "too_warm": ("stanza già calda", "room already warm"),
    "suspended": ("sospesa", "suspended"),
    "cycling": ("ciclo antiblocco", "valve exercise"),
    "paused": ("in pausa dopo un guasto", "paused after a failure"),
    "unavailable": ("non risponde", "not responding"),
}


def _get_area_name(hass: HomeAssistant, area_id: str) -> str:
    """Get human-readable area name from area registry."""
    try:
        area_reg = ar.async_get(hass)
        area = area_reg.async_get_area(area_id)
        return area.name if area else area_id
    except Exception:
        return area_id


def _get_room_display_name(hass: HomeAssistant, area_id: str) -> str:
    """Return the configured room label with a user-friendly capitalized fallback."""
    name: str | None = None
    try:
        store = hass.data.get(DOMAIN, {}).get("store")
        room = store.get_room(area_id) if store else None
        if room:
            configured = room.get("display_name")
            if isinstance(configured, str) and configured.strip():
                name = configured.strip()
    except Exception:
        pass
    if not name:
        name = _get_area_name(hass, area_id).strip() or area_id.replace("_", " ")
    return name[:1].upper() + name[1:]


def _manual_choice(room: dict) -> tuple:
    """The room settings that a person's request sets. The request ends when they change."""
    keys = ("override_type", "override_heat", "override_cool", "override_until", "room_hvac_mode")
    return tuple(room.get(key) for key in keys)


def _watched_settings(settings: dict, rooms: dict[str, dict]) -> dict[str, Any]:
    """Settings that change the heating statistics, so their changes can be shown with them."""
    defaults: dict[str, Any] = {
        "outdoor_temp_sensor": "",
        "comfort_weight": DEFAULT_COMFORT_WEIGHT,
        "heat_source_outdoor_hysteresis": HEAT_SOURCE_HYSTERESIS,
        "heat_source_min_switch_minutes": DEFAULT_HEAT_SOURCE_MIN_SWITCH_MINUTES,
        "power_budget_enabled": False,
        "power_budget_max_watts": None,
        "boiler_min_demand_rooms": None,
        "boiler_max_wait_minutes": None,
        "boiler_min_open_valves": None,
        "boiler_min_radiator_watts": 0,
        "power_wait_radiator_minutes": 0,
        "power_overload_shedding": True,
        "adaptive_comfort_enabled": False,
        "adaptive_comfort_max_offset": DEFAULT_ADAPTIVE_COMFORT_MAX_OFFSET,
    }
    watched: dict[str, Any] = {"version": VERSION}
    watched.update({key: settings.get(key, default) for key, default in defaults.items()})
    choice = settings.get("heat_source_choice")
    watched["heat_source_choice"] = choice.get("mode", "auto") if isinstance(choice, dict) else "auto"
    for group in settings.get("compressor_groups", []):
        for key, default in (
            ("min_run_minutes", DEFAULT_COMPRESSOR_MIN_RUN_MINUTES),
            ("min_off_minutes", DEFAULT_COMPRESSOR_MIN_OFF_MINUTES),
            ("start_margin", BANGBANG_HEAT_HYSTERESIS),
            ("modulate_minutes", 0),
            ("max_power_watts", 0),
        ):
            watched[f"group:{group['id']}|{key}"] = group.get(key, default)
    for area_id, room in rooms.items():
        if not room.get("is_outdoor"):
            for key in ("comfort_heat", "eco_heat", "heat_source_outdoor_threshold", "heat_source_ac_min_outdoor"):
                watched[f"room:{area_id}|{key}"] = room.get(key)
    return watched


def _coordination_priority(live: dict) -> float:
    """Score a room's next-cycle admission priority for shared AC capacity.

    Only a gap in the requested direction counts: a warm room needs no heating.
    """
    mode = live.get("requested_mode")
    target = live.get("heat_target" if mode == MODE_HEATING else "cool_target")
    if target is None:
        target = live.get("target_temp")

    def missing(temp: float | None) -> float:
        if temp is None or target is None or mode not in (MODE_HEATING, MODE_COOLING):
            return 0.0
        gap = float(target) - float(temp)
        return max(0.0, gap if mode == MODE_HEATING else -gap)

    gap = missing(live.get("current_temp"))
    predicted_gap = missing(live.get("predicted_temp"))
    # A refused room moves up slowly, by at most as much as a gap of 1 degree
    waiting_since = live.get("power_budget_waiting_since")
    waited = min(10.0, max(0.0, time.time() - waiting_since) / 120) if waiting_since else 0.0
    presence = 1.0 if live.get("q_occupancy", 0) else 0.0
    expected_power = float(live.get("predicted_power_w") or 0)
    return round(presence * 100 + gap * 10 + predicted_gap * 5 + waited - min(expected_power / 1000, 5), 2)


# Authoritative inventory of RoomMind-owned entity unique IDs. Per-room IDs use
# ``{DOMAIN}_{area_id}{suffix}``; the empty suffix is the canonical room climate.
# Exact matching keeps area IDs such as ``bedroom`` and ``bedroom_2`` distinct.
ROOM_ENTITY_SUFFIXES = (
    "",
    "_target_temp",
    "_mode",
    "_comfort_score",
    "_climate_control",
    "_dehumidification",
    "_dry_entity_type",
    "_heat_source_choice",
    "_fan",
    "_cover_auto",
    "_cover_paused",
    "_heat_source",
    "_heat_source_reason",
    "_power",
    "_energy_today",
    "_predicted_power",
    "_predicted_energy_1h",
    "_predicted_energy_confidence",
    "_energy_cost_today",
    "_predicted_energy_cost_1h",
    "_ac_efficiency",
    "_mold_surface_humidity",
    "_mold_exposure_7d",
    "_dehumidifier_status",
    "_air_quality",
    "_energy_suspended",
    "_adaptive_comfort",
)
# Suffixes only valid when the room has a CO2 or VOC sensor (#267).
AIR_QUALITY_ENTITY_SUFFIXES = ("_air_quality",)


def has_air_quality_sensor(room: dict) -> bool:
    """Whether a room judges its air (CO2 or VOC sensor, not outdoor) and gets the air quality entity."""
    return bool(room.get("co2_sensor") or room.get("voc_sensor")) and not room.get("is_outdoor", False)


def has_indoor_ac(room: dict) -> bool:
    """Whether a room has an AC that can be held, and gets the energy suspension entity."""
    return bool(get_ac_eids(room.get("devices", []))) and not room.get("is_outdoor", False)


# Room-state fields of the air quality (#267). The ventilation key is ``air_ventilation_active``:
# the fork's ``ventilation_active`` already means its smart ventilation (AC fan after cooling).
_NO_AIR_QUALITY: dict[str, Any] = {
    "co2": None,
    "voc": None,
    "air_quality_bad": False,
    "air_quality_reason": None,
    "air_ventilation_active": False,
}
# Suffixes only valid when the room has covers configured.
COVER_ENTITY_SUFFIXES = ("_cover_auto", "_cover_paused")
# Energy entities exist only when an indoor room has an AC power sensor configured.
ENERGY_ENTITY_SUFFIXES = (
    "_power",
    "_energy_today",
    "_predicted_power",
    "_predicted_energy_1h",
    "_predicted_energy_confidence",
    "_energy_cost_today",
    "_predicted_energy_cost_1h",
    "_ac_efficiency",
)

# Global RoomMind entities do not belong to an individual room and therefore
# must never be considered orphaned by the per-room cleanup pass.
GLOBAL_ENTITY_UNIQUE_IDS = frozenset(
    {
        f"{DOMAIN}_vacation",
        f"{DOMAIN}_climate_control",
        f"{DOMAIN}_boiler_demand",
        f"{DOMAIN}_boiler_open_valves",
        f"{DOMAIN}_available_power",
        f"{DOMAIN}_reserved_power",
        f"{DOMAIN}_boiler_active",
        f"{DOMAIN}_hydraulic_path_safe",
        f"{DOMAIN}_airing_recommended",
    }
)


def pet_entity_unique_ids(settings: dict) -> frozenset[str]:
    """Global entities of Pet Comfort Mode that the settings ask for; the switch only in manual mode."""
    if not settings.get("pet_comfort_enabled", False):
        return frozenset()
    suffixes = ["occupancy_mode", "pets_present", "pet_comfort_active"]
    if settings.get("pet_presence_mode", "always") == "manual":
        suffixes.append("pets_home")
    return frozenset(f"{DOMAIN}_{suffix}" for suffix in suffixes)


GLOBAL_SELECT_UNIQUE_IDS = frozenset({f"{DOMAIN}_heat_source_choice"})


def _room_entity_unique_ids(area_id: str) -> frozenset[str]:
    """Return every registered per-room unique ID for an area."""
    return frozenset(f"{DOMAIN}_{area_id}{suffix}" for suffix in ROOM_ENTITY_SUFFIXES)


def _match_room_entity(parts: str, rooms: dict) -> tuple[str, str] | None:
    """Match ``parts`` (a uid without the ``{DOMAIN}_`` prefix) to an owning room.

    Returns ``(area_id, suffix)`` when ``parts`` equals ``{area_id}{suffix}`` for
    an existing room and a known per-room suffix, else ``None``.

    Uses exact matching rather than prefix ``startswith`` so a shorter area_id
    (e.g. ``bedroom``) never falsely claims a longer room's entity
    (``bedroom_2_l_override``). (#340)
    """
    for area_id in rooms:
        for suffix in ROOM_ENTITY_SUFFIXES:
            if parts == f"{area_id}{suffix}":
                return area_id, suffix
    return None


def _keep_heat_source(plan: HeatSourcePlan, source: str, power_fraction: float, reason: str = "energy_hold") -> None:
    """Route a plan that heats to *source* instead of the one just evaluated."""
    if plan.active_sources in ("none", "inactive"):
        return
    active_types = set()
    if source in ("secondary", "heat_pump", "both", "hybrid"):
        active_types.add("ac")
    if source in ("primary", "boiler", "both", "hybrid"):
        active_types.add("thermostat")
    for command in plan.commands:
        command.active = command.device_type in active_types
        command.power_fraction = power_fraction if command.active else 0.0
        command.reason = reason
    plan.active_sources = source
    plan.reason = reason


@dataclass
class _HoldStop:
    """Progress of turning a held device off."""

    state: str = "pending"  # pending, confirmed, waiting_min_run or stop_failed
    attempts: int = 0
    last_attempt: float | None = None


class RoomMindCoordinator(DataUpdateCoordinator):
    """Central coordinator for RoomMind room data and state."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.entry = entry
        self.rooms: dict = {}
        self.outdoor_temp: float | None = None
        self.outdoor_temp_effective: float | None = None
        self._heat_gate_open: bool | None = None
        self._cool_gate_open: bool | None = None
        self.outdoor_temp_source: str = "none"
        self.outdoor_humidity: float | None = None
        self._outdoor_unavailable_cycles: int = 0
        self._outdoor_warning_sent: bool = False
        self._window_manager = WindowManager()
        # Occupancy sensors of every room, resting ones too: refreshed once per cycle
        self._occupancy_sensors: set[str] = set()
        self._window_impact_manager = WindowImpactManager()
        self._window_notification_throttler = NotificationThrottler()
        self._previous_modes: dict[str, str] = {}
        self._model_manager: RoomModelManager = RoomModelManager()
        self._model_loaded = False
        self._thermal_save_count: int = 0
        self._history_store: HistoryStore | None = None
        self._history_write_count: int = 0
        # Rotate on the first cycle too: restarts more frequent than the period would never rotate.
        self._history_rotate_count: int = HISTORY_ROTATE_CYCLES - 1
        self._vacation_clear_scheduled_for: float | None = None
        # Vacation raise against mold: (raised now, since when the wall asks for the other state)
        self._vacation_mold: dict[str, tuple[bool, float | None]] = {}
        self._pending_predictions: dict[str, float] = {}
        self._preconditioning_started_at: dict[str, float] = {}
        self._prediction_forecasts: dict[str, list[dict]] = {}
        self._weather_manager = WeatherManager(hass)
        self._current_q_solar: float = 0.0
        self.adaptive_comfort = AdaptiveComfortManager(hass, self._weather_manager)
        # Each room's offset of the last cycle, for the target forecast of the analytics page
        self.room_comfort: dict[str, RoomComfort] = {}
        # Valve protection (anti-seize)
        self._valve_manager = ValveManager(hass)
        # Mold risk tracking
        self._mold_manager = MoldManager(hass)
        self._dehumidifier_manager = DehumidifierManager(hass)
        self._dehumidifier_owned_saved: list[str | dict] = []
        # Window sensor dropouts as the dehumidifier sees them; persisted so reloads do not restart the grace period.
        self._window_dropouts: dict[str, float] = {}
        self._humidity_sensor_snapshot: dict = {}
        self._humidity_mold_snapshot: dict = {}
        # AC power history + adaptive consumption prediction
        self._energy_manager = EnergyManager(hass)
        self._mold_active_strategies: dict[str, str] = {}
        self._airing_rooms: set[str] = set()
        self._mold_bootstrapped: set[str] = set()
        self._mold_exposure: dict[str, float] = {}
        self._mold_exposure_at: dict[str, float] = {}
        self._mold_restore_modes: dict[str, str] = {}
        # ACs switched into DRY by mold prevention: (physical mode, room mode)
        # before the takeover. Never claim an AC that was already in DRY.
        self._mold_dry_original_modes: dict[str, dict[str, tuple[str, str | None]]] = {}
        self._humidity_dry_started: dict[str, float] = {}
        self._humidity_dry_retry_after: dict[str, float] = {}
        self._smart_ventilation_until: dict[str, float] = {}
        self._night_fan_modes: dict[str, str] = {}
        self._adaptive_fan_trend = HeatingTrend()
        self._adaptive_fan_attempts: dict[tuple[str, str], tuple[float, str | None, str]] = {}
        self._adaptive_fan_manual_until: dict[str, float] = {}
        self._swing_manual_until: dict[str, float] = {}
        self._swing_attempts: dict[tuple[str, str], tuple[float, str]] = {}
        # (area, AC) -> (swing before the night, night swing written); memory only, a restart forgets it
        self._swing_before_night: dict[tuple[str, str], tuple[str | None, str]] = {}
        # Residual heat tracking (heating → idle transition)
        self._residual_tracker = ResidualHeatTracker()
        # Learns each radiator room's afterglow; control reads it only with the room's switch
        self._residual_learner = ResidualHeatLearner()
        # Sensor lag after a stop on stored heat (afterglow control only)
        self._afterglow_reading = AfterglowReading()
        # Learns each AC's own-sensor offset from the room sensor (#461); applied only with the setting
        self._head_offsets = HeadOffsetTracker()
        self._start_power = StartPowerLearner()
        # Per AC: whether it showed a running compressor last cycle, and since when it shows running evidence
        self._ac_was_active: dict[str, bool] = {}
        self._ac_running_since: dict[str, float] = {}
        self._head_area: dict[str, str] = {}
        # Starts let through at their command (monotonic): a mode and its setpoint pass as one start
        self._start_dispatched: dict[str, float] = {}
        # Head-offset rises that may restart a compressor: entity -> (area, state before the rise)
        self._restart_intents: dict[str, tuple[str, tuple]] = {}
        # Rooms whose radiators heat while their AC waited for power, until the AC really runs:
        # area -> entered (monotonic), the choice then, when the wait began (wall clock)
        self._power_wait_fallback: dict[str, dict[str, Any]] = {}
        self._heat_source_choices: dict[str, str] = {}  # area -> the choice this cycle used
        self._heat_source_strategies: dict[str, str] = {}  # area -> the strategy this cycle used
        # area -> (strategy, monotonic) since its preferred source became unusable
        self._strategy_unusable_since: dict[str, tuple[str, float]] = {}
        # When a strategy's preferred source was last found unable to reach the target (P1)
        self._insufficient_since: dict[str, float] = {}
        # area -> the room's last hours while it is meant to be at its target (P2 comfort)
        self._comfort_history: dict[str, ComfortHistory] = {}
        # area -> when it began waiting for AC capacity (group slot or power), and when it last
        # stopped asking (the wait survives a short pause) — the aging of the capacity priority (P3)
        self._capacity_waiting_since: dict[str, float] = {}
        self._capacity_quiet_since: dict[str, float] = {}
        # area -> strategy whose fallback to radiators is running (its return waits for the boiler)
        self._strategy_fallback: dict[str, str] = {}
        # Heads that really run as the boiler's stand-in this cycle: only they wake an AC group master
        self._boiler_standin_acs: dict[str, set[str]] = {}
        # External holds (load shedding); the stop progress per device is memory only
        self._device_holds = DeviceHoldManager()
        self._hold_stops: dict[str, _HoldStop] = {}
        # EKF training accumulation
        self._ekf_training = EkfTrainingManager(self._model_manager)
        # Cover/blind automatic control
        from .managers.cover_manager import CoverManager

        self._cover_manager = CoverManager()
        self._cover_orchestrator = CoverOrchestrator(hass, self._cover_manager, self._model_manager)
        # Compressor group management (min-run / min-off protection)
        self._compressor_manager = CompressorGroupManager()
        # Heat source orchestration state (per room)
        self._heat_source_states: dict[str, str] = {}
        self._heat_source_changed_at: dict[str, float] = {}
        # Last AC/radiator choice and when it changed (monotonic), kept between two runs
        self._last_heat_source: dict[str, tuple[str, float]] = {}
        # A person's latest request per room: its settings and when (monotonic)
        self._manual_starts: dict[str, tuple[tuple, float]] = {}
        # Statistics page. The store is set once its data was read, so a failed read never
        # leads to overwriting it.
        self._heating_stats = HeatingStats()
        self._stats_loaded = False
        self._stats_store: Store | None = None
        self._stats_saved_at = 0.0
        self._power_budget_manager = PowerBudgetManager()
        self._boiler_manager = BoilerManager(hass)
        self._cold_rooms = ColdRoomManager()
        # People, pets or nobody at home, and the pet targets that follow from it
        self.occupancy = OccupancyManager(hass)
        self._pet_alerts = ColdRoomManager()
        self._boiler_alerts = ColdRoomManager()
        self._boiler_waiting: set[str] = set()  # rooms waiting for the boiler, for its alert
        # area -> monotonic time until which its radiator may still give heat opened for the boiler
        self._support_heat_until: dict[str, float] = {}
        self._pet_entity_uids: set[str] = set()
        # Track which rooms already have entity platform entities registered
        self._entity_areas: set[str] = set()
        self._energy_entity_areas: set[str] = set()
        # Min-run enforcement: timestamp when current non-idle mode started
        self._mode_on_since: dict[str, float] = {}
        # Sensor dropout fallback: last valid temperature per room
        self._last_valid_temps: dict[str, tuple[float, float]] = {}  # {area_id: (celsius, monotonic_ts)}
        # Last hours of temperature per room for the dashboard cards (in memory)
        self.recent_temps = RecentTemps()
        # The model's training inputs averaged per history row (analytics backtest)
        self._model_inputs = ModelInputs()
        # Startup guard: rooms with at least one valid temperature reading since
        # coordinator start. Full Control rooms send no device commands until then
        # (prevents the off/on bounce after HA restart while sensors are unavailable).
        # Capped at MAX_SENSOR_STALENESS after start so a never-reporting sensor
        # falls back to the same safety shutdown as a mid-operation dropout.
        self._had_valid_temp: set[str] = set()
        self._startup_ts: float = time.monotonic()
        self._startup_guard_warned: set[str] = set()
        # Out-of-range schedule block temps already warned about (#395), keyed by
        # (area_id, field, raw value) so the 30 s cycle does not flood the log.
        self._block_temp_warned: set[tuple[str, str, str]] = set()
        # Devices of deleted or resting rooms still to switch off (store-backed, #494)
        self._pending_shutdowns = PendingShutdowns()
        self._switch_entity_areas: set[str] = set()
        self._climate_control_switch_areas: set[str] = set()
        self._dry_switch_entity_areas: set[str] = set()
        self._dry_humidifier_entity_areas: set[str] = set()
        self._dry_entity_type_select_areas: set[str] = set()
        self._heat_source_select_areas: set[str] = set()
        self._binary_sensor_entity_areas: set[str] = set()
        self._air_quality_entity_areas: set[str] = set()
        self._energy_hold_entity_areas: set[str] = set()
        self._hold_recovery_until = 0.0
        # Air quality per room (CO2/VOC with hysteresis) and the ventilation RoomMind runs for it (#267)
        self._air_quality = AirQualityTracker()
        self._ventilation = VentilationController(hass)
        self._climate_entity_areas: set[str] = set()
        self._fan_entity_areas: set[str] = set()
        # Serialize physical climate commands per room.  The generation lets a
        # coordinator cycle discard a decision computed before a newer manual
        # command from the canonical climate entity.
        self._room_command_locks: dict[str, asyncio.Lock] = {}
        self._manual_command_generations: dict[str, int] = {}
        self.homekit_calls: deque[str] = deque(maxlen=50)  # Context IDs of recent HomeKit calls
        # Per-entity cache of schedule blocks; fallback when schedule.get_schedule fails (#308)
        self._schedule_blocks_cache: dict[str, dict] = {}
        # Entity platform callbacks, set by platform async_setup_entry
        self.async_add_entities: Any = None
        self.async_add_switch_entities: Any = None
        self.async_add_humidifier_entities: Any = None
        self.async_add_select_entities: Any = None
        self.async_add_climate_entities: Any = None
        self.async_add_fan_entities: Any = None
        self.async_add_binary_sensor_entities: Any = None

    async def _async_update_data(self) -> dict:
        """Fetch and compute state for all rooms.

        This is the central loop that:
        1. Reads current temperatures from sensor entities
        2. Evaluates active schedule for each room
        3. Determines heating/cooling action per room
        4. Applies climate control commands
        5. Returns state dict consumed by sensor entities
        """
        store = self.hass.data[DOMAIN]["store"]
        all_rooms = store.get_rooms()
        self._occupancy_sensors = all_occupancy_sensors(all_rooms)
        # Running rooms only: a room whose area was deleted rests (#494)
        rooms = rooms_with_area(self.hass, all_rooms)
        command_generations = self._manual_command_generations.copy()

        # Read outdoor sensors from global settings
        settings = store.get_settings()
        self.occupancy.update(settings)
        if (occupancy_state := self.occupancy.unsaved()) is not None:
            try:
                await store.async_save_settings({"occupancy_state": occupancy_state})
            except Exception:  # kept in memory, the next save writes it
                _LOGGER.exception("Saving the occupancy failed")
        outdoor_sensor_id = settings.get("outdoor_temp_sensor")
        raw_outdoor = read_sensor_value(self.hass, outdoor_sensor_id, "global", "outdoor temperature")
        self.outdoor_temp = (
            ha_temp_to_celsius(self.hass, raw_outdoor, entity_id=outdoor_sensor_id) if raw_outdoor is not None else None
        )
        self.outdoor_humidity = read_sensor_value(
            self.hass, settings.get("outdoor_humidity_sensor"), "global", "outdoor humidity"
        )

        # Effective outdoor temperature: sensor → weather entity → none.
        # The EKF must not train with a degenerate fallback (e.g. room temp);
        # see _async_process_room where this gates EKF updates.
        self.outdoor_temp_effective, self.outdoor_temp_source = self._resolve_outdoor_temp(settings)
        self._update_outdoor_unavailable_notification(settings)
        settings = self._apply_outdoor_gate_hysteresis(settings)

        # Load compressor groups from settings (every cycle, cheap)
        self._compressor_manager.load_groups(settings.get("compressor_groups", []))

        # Load thermal model and valve actuation data from store (once)
        if not self._model_loaded:
            thermal_data = store.get_thermal_data()
            if thermal_data:
                self._model_manager = RoomModelManager.from_dict(thermal_data)
                self._ekf_training._model_manager = self._model_manager
                self._cover_orchestrator._model_manager = self._model_manager
            self._valve_manager.load_actuation_data(settings.get("valve_last_actuation", {}))
            self._ventilation.load_state(settings.get("ventilation_state", {}))
            self._dehumidifier_manager.load_learned(store.get_dehumidifier_data())
            self._dehumidifier_owned_saved = self._dehumidifier_manager.load_owned(
                settings.get("dehumidifier_owned", [])
            )
            self._dehumidifier_manager.load_laundry(settings.get("dehumidifier_laundry", {}))
            self._window_dropouts = dict(settings.get("dehumidifier_window_dropouts", {}))
            self._head_offsets.load_state(settings.get("ac_head_offsets", {}))
            self._start_power.load_state(settings.get("ac_start_power", {}))
            self.adaptive_comfort.load_state(settings.get("adaptive_comfort_state"), time.time())
            self._device_holds.load(settings.get("device_holds"), time.time())
            for held_eid in self._device_holds.held_devices():
                self._compressor_manager.assume_just_stopped(held_eid)
            # Merged, not replaced: a room deleted before the first cycle is already queued
            loaded = PendingShutdowns(settings.get("pending_shutdowns", {}))
            for _eid, entry in self._pending_shutdowns.open_entries():
                for area_id in entry["areas"]:
                    loaded.queue(area_id, [entry["device"]], entry["since"])
            self._pending_shutdowns = loaded
            self._model_loaded = True

        # Before any other command of this cycle
        await self._async_enforce_holds()

        await self._async_load_statistics()

        # Initialize history store (once)
        if self._history_store is None:
            self._history_store = HistoryStore(self.hass.config.path(".storage/roommind_history"))

        # Rebuild energy-learning statistics from persisted RoomMind history after
        # restart. Only rows written by versions with power fields contribute.
        if self._history_store is not None:
            for area_id, room in rooms.items():
                if not _room_has_power_sensor(room):
                    continue
                if not self._energy_manager.needs_bootstrap(area_id):
                    continue
                try:
                    detail = await self.hass.async_add_executor_job(
                        self._history_store.read_detail, area_id, 14 * 24 * 3600
                    )
                    history = await self.hass.async_add_executor_job(
                        self._history_store.read_history, area_id, 30 * 24 * 3600
                    )
                    self._energy_manager.bootstrap(area_id, history + detail)
                except Exception:
                    _LOGGER.warning(
                        "Energy history bootstrap failed for '%s', retrying at next start", area_id, exc_info=True
                    )
                    # Mark the room as done so the history is not re-read every cycle.
                    self._energy_manager.bootstrap(area_id, [])

        # Mold persistence timers survive restarts: replay the last hours of
        # RoomMind's own history once per room before the first evaluation.
        if self._history_store is not None and (
            settings.get("mold_detection_enabled") or settings.get("mold_prevention_enabled")
        ):
            for area_id, room in rooms.items():
                f_rsi = float(room.get("mold_f_rsi", DEFAULT_MOLD_F_RSI) or DEFAULT_MOLD_F_RSI)
                if area_id not in self._mold_bootstrapped:
                    self._mold_bootstrapped.add(area_id)
                    try:
                        rows = await self.hass.async_add_executor_job(
                            self._history_store.read_detail, area_id, MOLD_BOOTSTRAP_LOOKBACK_SECONDS
                        )
                        self._mold_manager.bootstrap(area_id, rows, settings, f_rsi=f_rsi)
                    except Exception:
                        _LOGGER.warning("Mold timer bootstrap failed for '%s'", area_id)
                # Hourly: hours of near-condensation on the coldest wall this week.
                if time.time() - self._mold_exposure_at.get(area_id, 0.0) >= MOLD_EXPOSURE_REFRESH_SECONDS:
                    self._mold_exposure_at[area_id] = time.time()
                    try:
                        window = MOLD_EXPOSURE_DAYS * 24 * 3600
                        history = await self.hass.async_add_executor_job(
                            self._history_store.read_history, area_id, window
                        )
                        detail = await self.hass.async_add_executor_job(
                            self._history_store.read_detail, area_id, window
                        )
                        self._mold_exposure[area_id] = mold_exposure_hours(history + detail, f_rsi)
                    except Exception:
                        _LOGGER.warning("Mold exposure history failed for '%s'", area_id)

        for area_id in self._power_budget_manager.priorities():
            # Live: the request may be newer than this cycle's snapshot
            live_room = store.get_room(area_id)
            choice = self._power_budget_manager.priority_choice(area_id)
            if area_id not in rooms or live_room is None or _manual_choice(live_room) != choice:
                self._power_budget_manager.release_priority(area_id)

        # Bootstrap before building budget reservations: the first coordinator
        # cycle after a restart can use historical AC peaks without waiting for
        # live samples. Running loads are already included by the house meter.
        self._power_budget_manager.begin_cycle(
            self.hass,
            settings,
            **read_loads(self.hass, self._energy_manager, rooms, budget_w=self._ac_budget_w),
            one_at_a_time=self.starts_one_at_a_time(),
        )
        # Before any room may start an AC: the meter says too much is running already
        meter_load = self._power_budget_manager.house_load
        if isinstance(self.hass.data.get(DOMAIN), dict):
            self.hass.data[DOMAIN][START_GATE] = self._gate_start
        # First: a peer seen stopped spoils its join window before this reading may close it
        self._observe_ac_heads(rooms)
        if self._power_budget_manager.reading_is_new:
            self._start_power.reading(meter_load, time.monotonic())
        try:
            await self._async_shed_overload(rooms, settings)
        except Exception:
            _LOGGER.exception("Switching off an AC for the overload failed")

        room_states: dict[str, dict] = {}

        # Read weather forecast once for all rooms
        outdoor_forecast = await self._weather_manager.async_read_forecast(settings)

        # Update cover orchestrator with cloud forecast for solar trajectory prediction
        self._cover_orchestrator.set_cloud_series(WeatherManager.extract_cloud_series(outdoor_forecast))

        # Compute solar irradiance once per cycle
        cloud_coverage = None
        weather_entity = settings.get("weather_entity")
        if weather_entity:
            ws = self.hass.states.get(weather_entity)
            if ws:
                cloud_coverage = ws.attributes.get("cloud_coverage")
        self._current_q_solar = compute_q_solar_norm(
            self.hass.config.latitude,
            self.hass.config.longitude,
            time.time(),
            cloud_coverage,
        )
        self.adaptive_comfort.begin_cycle(settings, self.outdoor_temp_effective, time.time())

        async with self._dehumidifier_manager.lock:
            rooms = rooms_with_area(self.hass, store.get_rooms())
            dropouts: dict[str, float] = {}
            if any(room.get("dehumidifier") for room in rooms.values()):
                windows = {a: self._read_window_states(r) for a, r in rooms.items()}
                dropouts = track_dropouts(self._window_dropouts, {e: s for w in windows.values() for e, s in w.items()})
                self._humidity_sensor_snapshot = {
                    area_id: self._read_room_sensors(room, area_id) for area_id, room in rooms.items()
                }
                self._dehumidifier_manager.prepare(
                    rooms,
                    settings,
                    {a: values[2] for a, values in self._humidity_sensor_snapshot.items()},
                    {a: self._window_manager.peek_open(a, states, dropouts) for a, states in windows.items()},
                )
                self._humidity_mold_snapshot = {
                    a: await self._evaluate_mold_risk(a, values[0], values[2], settings, rooms[a])
                    for a, values in sorted(self._humidity_sensor_snapshot.items())
                    if not rooms[a].get("is_outdoor")
                }
                self._dehumidifier_manager.collect(
                    rooms,
                    {a: values[2] for a, values in self._humidity_sensor_snapshot.items()},
                    self._humidity_mold_snapshot,
                )
                await self._dehumidifier_manager.apply(self._power_budget_manager)
            else:
                self._dehumidifier_manager.prepare({}, settings, {}, {})
        # Who owns a running unit must survive a restart, or the run turns "manual".
        owned = self._dehumidifier_manager.owned_state()
        if owned != self._dehumidifier_owned_saved:
            await store.async_save_settings({"dehumidifier_owned": owned})
            self._dehumidifier_owned_saved = owned
        if dropouts != self._window_dropouts:
            await store.async_save_settings({"dehumidifier_window_dropouts": dropouts})
            self._window_dropouts = dropouts
        await self._async_save_laundry()

        await self._async_process_pending_shutdowns()

        priorities = {area_id: _coordination_priority(self.rooms.get(area_id, {})) for area_id in rooms}
        tiers = {area_id: self._capacity_tier(area_id, rooms[area_id]) for area_id in rooms}
        manual = self._power_budget_manager.priorities()
        room_order = sorted(
            rooms,
            key=lambda area_id: (
                manual.index(area_id) if area_id in manual else len(manual),
                -tiers[area_id]["effective"],
                # At the top tier the longest waiter goes first: no room waits for ever
                self._capacity_waiting_since.get(area_id, math.inf)
                if tiers[area_id]["effective"] >= CAPACITY_TIER_MAX
                else 0.0,
                -priorities[area_id],
                area_id,
            ),
        )
        for rank, area_id in enumerate(room_order, start=1):
            room = rooms[area_id]
            # Live, not this cycle's snapshot: a room deleted or resting since the cycle began
            if not self._room_still_runs(area_id):
                self._model_inputs.unusable(area_id)
                continue
            room_began = time.monotonic()
            was_on = {
                eid for eid in get_ac_eids(room.get("devices", [])) if is_compressor_active(self.hass.states.get(eid))
            }
            processed: dict | None = None
            try:
                processed = room_state = await self._async_process_room(
                    room,
                    settings,
                    outdoor_forecast,
                    command_generation=command_generations.get(area_id, 0),
                )
                if not self._room_still_runs(area_id):
                    # Paused or deleted while it was processed: its state is not used, and what
                    # the processing recorded again is forgotten
                    if store.get_room(area_id) is not None:
                        self._forget_room(area_id)
                    continue
                refusal = self._power_budget_manager.denial(area_id)
                room_state["power_budget_reason"] = refusal
                fallback = self._power_wait_fallback.get(area_id)
                if fallback is not None and fallback["wait_since"] is not None:
                    # The same wait goes on while the radiators cover it, refused or not
                    room_state["power_budget_waiting_since"] = fallback["wait_since"]
                else:
                    room_state["power_budget_waiting_since"] = (
                        self.rooms.get(area_id, {}).get("power_budget_waiting_since") or time.time()
                        if refusal
                        else None
                    )
                self._note_capacity_wait(area_id, room_state)
                room_state["compressor_protection_detail"] = self._cap_only(area_id, room, room_state)
                room_state["capacity_priority"] = tiers[area_id]
                room_state["coordination_priority"] = priorities[area_id]
                room_state["coordination_rank"] = rank
                room_states[area_id] = room_state
            except Exception:
                _LOGGER.exception("Room '%s': processing failed, skipping", area_id)
                # A cycle without training: this interval's model inputs are not replayable
                self._model_inputs.unusable(area_id)
            finally:
                activated = {eid for eid in get_ac_eids(room.get("devices", [])) if activated_since(eid, room_began)}
                if activated:
                    self._power_budget_manager.start(area_id)
                self._compressor_manager.drop_planned(area_id)
                if started := activated - was_on:
                    others = {e for r in rooms.values() for e in get_ac_eids(r.get("devices", []))} - started
                    running = {e for e in others if is_compressor_active(self.hass.states.get(e))}
                    heating = processed is not None and processed.get("mode") == MODE_HEATING
                    one = len(started) == 1 and len(get_ac_eids(room.get("devices", []))) == 1
                    settled = self._settled_peers(next(iter(started))) if one and heating and running else set()
                    self._start_power.started(
                        area_id,
                        meter_load,
                        time.monotonic(),
                        alone=one and not running and heating,
                        # Only settled compressors of its own group run: what joining costs
                        join_peers=frozenset(running) if settled and running <= settled else None,
                    )
                self._discard_restart_intents(room)
                self._update_manual_priority(area_id, room, processed)

        self._humidity_sensor_snapshot = {}
        self._humidity_mold_snapshot = {}

        # Against the live config, not this cycle's snapshot: a save during the cycle released
        # a valve the snapshot may just have pinned again (#413)
        try:
            # Control off: only the degrees RoomMind set go back, no setpoint; bypass TRVs are the boiler's
            live_settings = store.get_settings()
            live_rooms = store.get_rooms()
            running_rooms = rooms_with_area(self.hass, live_rooms)
            running = {e for r in running_rooms.values() for e in get_all_entity_ids(r.get("devices", []))}
            await async_release_orphaned_valves(
                self.hass,
                configured_valves(running_rooms),
                hand_back=self._live_climate_control_active(),
                skip=self._boiler_manager.owned_valves(live_settings),
                # A resting room's valve goes back without its old target (#494)
                no_hand_back={
                    e
                    for area_id, r in live_rooms.items()
                    if area_id not in running_rooms
                    for e in get_all_entity_ids(r.get("devices", []))
                }
                - running,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Releasing unconfigured valves failed", exc_info=True)

        await self._async_reconcile_ventilation(room_states)

        # Attach measured AC power, daily integrated energy and learned
        # consumption forecasts to each room before entities/history consume it.
        for area_id, room_state in room_states.items():
            room = rooms.get(area_id, {})
            if ac_eids := get_ac_eids(room.get("devices", [])):
                room_state["heating_recovery"] = {eid: self._head_offsets.recovery_snapshot(eid) for eid in ac_eids}
            if not _room_has_power_sensor(room):
                continue
            room_state.update(self._energy_manager.update_room(area_id, room, room_state, self.outdoor_temp_effective))
            measured = self._start_power.estimate(area_id)
            heating = room_state.get("power_budget_estimates", {}).get("heating")
            if measured is not None and heating is not None and measured * START_POWER_MARGIN > heating["watts"]:
                # The meter's rise at the room's starts decides the reservation (_ac_budget_w)
                samples = len(self._start_power.get_state().get(area_id, []))
                heating.update(watts=round(measured * START_POWER_MARGIN, 1), source="meter", samples=samples)
            price = max(0.0, float(settings.get("energy_price_per_kwh", 0) or 0))
            room_state["energy_cost_today_eur"] = (
                round(room_state["ac_energy_today_kwh"] * price, 2)
                if room_state.get("ac_energy_today_kwh") is not None and price > 0
                else None
            )
            room_state["predicted_energy_cost_1h_eur"] = (
                round(room_state["predicted_energy_1h_kwh"] * price, 2)
                if room_state.get("predicted_energy_1h_kwh") is not None and price > 0
                else None
            )

        # Control master devices based on aggregate room demand
        await self._async_control_master_devices(room_states, rooms, settings)
        boiler_demand = self._boiler_demand_rooms(room_states, rooms, settings)
        boiler_was_starting = self._boiler_manager.state == BoilerState.PREOPENING
        await self._boiler_manager.async_reconcile(
            settings,
            boiler_demand,
            self._boiler_valves_per_room(boiler_demand, rooms),
            {area_id: get_trv_eids(room.get("devices", [])) for area_id, room in rooms.items()},
            configured_valves(rooms),
            {
                device["entity_id"]: float(device.get("radiator_power_watts") or 0)
                for room in rooms.values()
                for device in room.get("devices", [])
                if device.get("type") == DEVICE_TYPE_TRV and device.get("entity_id")
            },
            support=self._boiler_support_candidates(rooms, room_states, settings),
        )

        await self._async_check_cold_rooms(rooms, settings)
        await self._async_check_boiler_alert(room_states, settings, boiler_was_starting)
        await self._async_check_boiler_idle(settings)
        await self._async_check_pet_alerts(rooms, room_states, settings)

        try:
            await self._async_record_statistics(room_states, rooms, settings)
        except Exception:
            _LOGGER.exception("Recording the heating statistics failed")

        await self._async_record_recent_temps(room_states)

        # Record to history store (throttled)
        learning_disabled = set(settings.get("learning_disabled_rooms", []))
        self._history_write_count += 1
        if self._history_write_count >= HISTORY_WRITE_CYCLES and self._history_store:
            self._history_write_count = 0
            for area_id, rs in room_states.items():
                if area_id in learning_disabled:
                    continue
                current_temp = rs.get("current_temp")
                mode = rs.get("mode", MODE_IDLE)
                target_temp = rs.get("target_temp")
                # Use the prediction made *last* write cycle for the
                # current timestamp — this compares "what the model
                # predicted would happen" vs "what actually happened".
                predicted = self._pending_predictions.pop(area_id, None)
                try:
                    await self.hass.async_add_executor_job(
                        self._history_store.record,
                        area_id,
                        {
                            "room_temp": rs.get("current_temp_raw", current_temp),
                            "outdoor_temp": self.outdoor_temp_effective,
                            "target_temp": target_temp,
                            "mode": mode,
                            "predicted_temp": predicted,
                            "window_open": rs.get("window_open", False),
                            "heating_power": rs.get("heating_power", 0),
                            "solar_irradiance": round(self._current_q_solar, 3),
                            "blind_position": rs.get("blind_position"),
                            "cover_reason": rs.get("cover_reason", ""),
                            "device_setpoint": rs.get("device_setpoint"),
                            "occupancy": rs.get("q_occupancy", 0.0) > 0,
                            "current_humidity": rs.get("current_humidity"),
                            "energy_mode": rs.get("energy_mode"),
                            "ventilation_active": any(
                                (state := self.hass.states.get(entity_id)) is not None and state.state == "fan_only"
                                for entity_id in get_ac_eids(rooms.get(area_id, {}).get("devices", []))
                            ),
                            "ac_power_w": rs.get("ac_power_w"),
                            "ac_device_power_w": rs.get("ac_device_power_w"),
                            "ac_energy_today_kwh": rs.get("ac_energy_today_kwh"),
                            "predicted_power_w": rs.get("predicted_power_w"),
                            "predicted_device_power_w": rs.get("predicted_device_power_w"),
                            "predicted_energy_1h_kwh": rs.get("predicted_energy_1h_kwh"),
                            "energy_learning_samples": rs.get("energy_learning_samples"),
                            "energy_prediction_confidence": rs.get("energy_prediction_confidence"),
                            "window_open_minutes": rs.get("window_open_minutes"),
                            "window_impact_c": rs.get("window_impact_c"),
                            "ac_efficiency_status": rs.get("ac_efficiency_status"),
                            "ac_efficiency_reason": rs.get("ac_efficiency_reason"),
                            "heat_target": rs.get("heat_target"),
                            "cool_target": rs.get("cool_target"),
                            "target_reason": rs.get("target_reason", ""),
                            "occupancy_mode": (
                                self.occupancy.status.mode if settings.get("pet_comfort_enabled", False) else ""
                            ),
                            **comfort_history_sample(rs.get("adaptive_comfort")),
                            **self._model_inputs.take(area_id),
                            **self._dehumidifier_manager.history_sample(area_id),
                        },
                    )
                except Exception:
                    _LOGGER.warning("History record failed for '%s'", area_id)
                # Compute prediction for the *next* write cycle (~3 min ahead)
                room_config = rooms.get(area_id, {})
                if (
                    current_temp is not None
                    and self.outdoor_temp_effective is not None
                    and not room_config.get("is_outdoor", False)
                ):
                    try:
                        is_window_open = rs.get("window_open", False)
                        if is_window_open:
                            raw_pred = self._model_manager.predict_window_open(
                                area_id,
                                current_temp,
                                self.outdoor_temp_effective,
                                3.0,
                            )
                        else:
                            model = self._model_manager.get_model(area_id)
                            hp = rs.get("heating_power", 100) / 100.0
                            Q = (
                                hp * model.Q_heat
                                if mode == "heating"
                                else (-hp * model.Q_cool if mode == "cooling" else 0.0)
                            )
                            raw_pred = model.predict(
                                current_temp,
                                self.outdoor_temp_effective,
                                Q,
                                3.0,
                                q_solar=self._current_q_solar * rs.get("shading_factor", 1.0),
                            )
                        # Sanity clamp: prevent unrealistic jumps in one prediction step
                        clamped = max(
                            current_temp - MAX_PREDICTION_DELTA, min(current_temp + MAX_PREDICTION_DELTA, raw_pred)
                        )
                        self._pending_predictions[area_id] = round(clamped, 2)
                    except Exception:
                        pass
            # Rows written: every room starts a new interval of model inputs
            self._model_inputs.reset()

        # Save thermal data periodically
        self._thermal_save_count += 1
        if self._thermal_save_count >= THERMAL_SAVE_CYCLES or self._dehumidifier_manager.dirty:
            self._thermal_save_count = 0
            self._dehumidifier_manager.dirty = False
            store.set_dehumidifier_data(self._dehumidifier_manager.learned)
            await store.async_save_thermal_data(self._model_manager.to_dict())

        # Rotate history periodically
        self._history_rotate_count += 1
        if self._history_rotate_count >= HISTORY_ROTATE_CYCLES and self._history_store:
            self._history_rotate_count = 0
            for area_id in rooms:
                try:
                    await self.hass.async_add_executor_job(self._history_store.rotate, area_id)
                except Exception:
                    _LOGGER.warning("History rotation failed for '%s'", area_id)

        # Valve protection: finish active cycles (runs every tick, cheap).
        # Pass a {eid: devices[]} map so idle_action is respected when the
        # cycle closes (idle_action="low" TRVs stay awake instead of being
        # hard-turned-off).
        await self._valve_manager.async_finish_cycles(build_rooms_devices_map(rooms))

        # Valve protection: check for stale valves (throttled)
        if self._valve_manager.should_run_cycle_check():
            # Live running rooms only: a room deleted or resting since the cycle began is not cycled
            live_rooms = rooms_with_area(self.hass, store.get_rooms())
            await self._valve_manager.async_check_and_cycle(
                {area_id: room for area_id, room in rooms.items() if area_id in live_rooms},
                settings,
                # Re-checked before each command: a room resting or deleted meanwhile (#494)
                still_owned=lambda eid: eid in self._running_devices() and eid not in self.support_valves,
            )

        # Persist learned AC head offsets (piggyback on thermal save cycle)
        self._head_offsets.prune({eid for r in store.get_rooms().values() for eid in get_ac_eids(r.get("devices", []))})
        if self._head_offsets.dirty and self._thermal_save_count == 0:
            await store.async_save_settings({"ac_head_offsets": self._head_offsets.get_state()})
            self._head_offsets.dirty = False
        if self._thermal_save_count == 0 and (comfort_state := self.adaptive_comfort.get_state()):
            await store.async_save_settings({"adaptive_comfort_state": comfort_state})
        if self._start_power.dirty:
            await store.async_save_settings({"ac_start_power": self._start_power.get_state()})
            self._start_power.dirty = False

        # Persist valve actuation timestamps (piggyback on thermal save cycle)
        if self._valve_manager.actuation_dirty and self._thermal_save_count == 0:
            await store.async_save_settings({"valve_last_actuation": self._valve_manager.get_actuation_data()})
            self._valve_manager.actuation_dirty = False

        await self._async_expire_holds()
        for area_id, room_state in room_states.items():
            if has_indoor_ac(rooms.get(area_id, {})):
                room_state["energy_holds"] = self.room_hold_status(area_id)

        self.rooms = room_states
        from .repairs import async_sync_room_issues

        await async_sync_room_issues(self.hass, room_states, rooms)
        budget = self._power_budget_manager.status()
        self._power_budget_manager.end_cycle()
        return {
            "rooms": room_states,
            "boiler_demand": self._boiler_manager.demand_count,
            "boiler_open_valves": len(self._boiler_manager.open_valves),
            "boiler_diagnostics": self._boiler_manager.diagnostics(),
            "boiler_active": self._boiler_manager.state.value == "on",
            "hydraulic_path_safe": self._boiler_manager.path_safe,
            "airing_rooms": sorted(a for a, r in room_states.items() if r.get("airing_recommended")),
            "outdoor_abs_humidity": (
                round(absolute_humidity(self.outdoor_temp_effective, self.outdoor_humidity), 1)
                if self.outdoor_temp_effective is not None and self.outdoor_humidity is not None
                else None
            ),
            "available_power": budget.available_watts,
            "reserved_power": budget.reserved_watts,
            "power_sensor_healthy": budget.sensor_healthy,
            "power_sensor_age_seconds": budget.sensor_age_seconds,
        }

    async def _async_load_statistics(self) -> None:
        if self._stats_loaded:
            return
        self._stats_loaded = True
        self._stats_saved_at = time.time()
        try:
            store: Store = Store(self.hass, 1, f"{DOMAIN}_statistics")
            self._heating_stats.load(await store.async_load())
            self._stats_store = store
        except Exception:
            _LOGGER.exception("The heating statistics could not be read, new ones are not saved until a restart")

    async def async_save_model(self, settings_changes: dict | None = None) -> None:
        """Write the learned models now, with *settings_changes* in the same write.

        Leaves the periodic save schedule and the dehumidifier's dirty flag alone.
        """
        store = self.hass.data[DOMAIN]["store"]
        store.set_dehumidifier_data(self._dehumidifier_manager.learned)
        await store.async_save_thermal_data(self._model_manager.to_dict(), settings_changes)

    async def async_save_on_stop(self, _event: Event | None = None) -> None:
        """Save statistics and learned models on shutdown and unload."""
        await self.async_save_statistics()
        try:
            await self.async_save_model()
        except Exception:
            _LOGGER.exception("Saving the learned models failed")

    async def async_save_statistics(self, _event: Event | None = None) -> None:
        """Save the heating statistics now (also on shutdown)."""
        if self._stats_store is None:
            return
        self._stats_saved_at = time.time()
        try:
            await self._stats_store.async_save(self._heating_stats.to_dict())
        except Exception:
            _LOGGER.exception("Saving the heating statistics failed")

    async def _async_record_statistics(
        self, room_states: dict[str, dict], rooms: dict[str, dict], settings: dict
    ) -> None:
        """Hand this cycle's sample to the statistics."""
        acs = {eid for room in rooms.values() for eid in get_ac_eids(room.get("devices", []))}
        units: dict[str, bool | None] = {eid: self._is_set_to_heat(eid) for eid in acs}
        boiler = settings.get("boiler_entity") or ""
        if boiler:
            units[boiler] = False if self._boiler_manager.stuck else self._boiler_manager.reported_on
        controlled = settings.get("climate_control_active", True)
        samples = {
            area_id: sample
            for area_id, state in room_states.items()
            if controlled and (sample := self._comfort_sample(rooms.get(area_id, {}), state)) is not None
        }
        reasons = [state.get("compressor_protection_reason") for state in room_states.values()]
        self._heating_stats.update(
            time.time(),
            dt_util.now().date().isoformat(),
            units=units,
            outdoor=self.outdoor_temp_effective,
            power={
                eid: watts
                for state in room_states.values()
                for eid, watts in (state.get("ac_device_power_w") or {}).items()
            },
            waits={
                "power": sum(bool(state.get("power_budget_reason")) for state in room_states.values()),
                "min_off": reasons.count("min_off"),
                "start_margin": reasons.count("start_margin"),
                "max_active": reasons.count("max_active"),
            },
            rooms=samples,
            sources={
                area_id: state.get("active_heat_sources") if state.get("commanded_mode") == MODE_HEATING else None
                for area_id, state in room_states.items()
            },
            settings=_watched_settings(settings, rooms),
            not_outdoor={boiler} if boiler else set(),
        )
        from .repairs import sync_outdoor_sensor_issue

        sync_outdoor_sensor_issue(self.hass, self._heating_stats.outdoor_suspect)
        if time.time() - self._stats_saved_at >= STATISTICS_SAVE_SECONDS:
            await self.async_save_statistics()

    def _is_set_to_heat(self, entity_id: str) -> bool | None:
        """Whether a climate device is set to heat, None while unknown."""
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        if state.state in ("auto", "heat_cool"):
            return bool(state.attributes.get("hvac_action") == "heating")
        return bool(state.state == "heat")

    @staticmethod
    def _comfort_sample(room: dict, state: dict) -> RoomSample | None:
        """The room's comfort now, None when it is not meant to be at its target."""
        # Against the user's own target: the adaptive offset must not turn up as missing heat
        temp, target = state.get("current_temp"), state.get("base_heat_target", state.get("heat_target"))
        if (
            temp is None
            or target is None
            or state.get("window_open")
            or state.get("window_pending")
            or state.get("force_off")
            or room.get("is_outdoor")
            or not room.get("climate_control_enabled", True)
            or room.get("climate_mode") == CLIMATE_MODE_COOL_ONLY
        ):
            return None
        return RoomSample(float(temp), float(target))

    def _read_room_sensors(
        self,
        room: dict,
        area_id: str,
    ) -> tuple[float | None, float | None, float | None, bool]:
        """Read temperature and humidity sensors for a room.

        Returns (current_temp, current_temp_raw, current_humidity, has_external_sensor).
        """
        temp_sensor_id = room.get("temperature_sensor")
        has_external_sensor = bool(temp_sensor_id)

        raw_temp = read_sensor_value(self.hass, temp_sensor_id, area_id, "temperature")
        current_temp = (
            ha_temp_to_celsius(self.hass, raw_temp, entity_id=temp_sensor_id) if raw_temp is not None else None
        )

        # Fallback: read current_temperature from first thermostat/AC if no external sensor
        if current_temp is None and not has_external_sensor:
            raw_dev = self._read_device_temp(room)
            current_temp = ha_temp_to_celsius(self.hass, raw_dev) if raw_dev is not None else None

        # --- Sensor dropout fallback: use cached temp if fresh enough ---
        current_temp_raw = current_temp  # preserve original for EKF/history

        if current_temp is not None:
            self._last_valid_temps[area_id] = (current_temp, time.monotonic())
            self._had_valid_temp.add(area_id)
        elif area_id in self._last_valid_temps:
            cached_temp, cached_ts = self._last_valid_temps[area_id]
            if time.monotonic() - cached_ts < MAX_SENSOR_STALENESS:
                current_temp = cached_temp
                _LOGGER.debug(
                    "Room '%s': sensor unavailable, using cached temp %.1f°C (age %.0fs)",
                    area_id,
                    cached_temp,
                    time.monotonic() - cached_ts,
                )
            else:
                del self._last_valid_temps[area_id]

        current_humidity = read_sensor_value(self.hass, room.get("humidity_sensor"), area_id, "humidity")
        current_humidity = self._dehumidifier_manager.room_humidity(room, current_humidity)

        return current_temp, current_temp_raw, current_humidity, has_external_sensor

    def _resolve_outdoor_temp(self, settings: dict) -> tuple[float | None, str]:
        """Return (temp, source) for the current cycle.

        Source is one of:
          - "sensor": primary outdoor_temp_sensor delivered a value
          - "weather": weather_entity attribute "temperature" delivered a value
          - "none": neither source available

        ``self.outdoor_temp`` remains the raw sensor reading for diagnostics;
        the result of this method is stored in ``self.outdoor_temp_effective``
        and is the canonical value all consumers (EKF, MPC, cover, heat-source,
        analytics, mold) use. EKF training is gated on a non-None effective
        temperature so the filter never trains with a degenerate fallback
        (e.g. room temp), which would cause the alpha state to drift to the
        upper bound — see #301.
        """
        if self.outdoor_temp is not None:
            return self.outdoor_temp, "sensor"

        weather_eid = settings.get("weather_entity") or ""
        if weather_eid:
            ws = self.hass.states.get(weather_eid)
            if ws is not None and ws.state not in ("unavailable", "unknown"):
                temp_attr = ws.attributes.get("temperature")
                if isinstance(temp_attr, (int, float)) and not isinstance(temp_attr, bool):
                    try:
                        converted = ha_temp_to_celsius(self.hass, float(temp_attr), entity_id=weather_eid)
                    except OverflowError:  # an int beyond the float range
                        converted = None
                    if converted is not None and math.isfinite(converted):
                        return converted, "weather"

        return None, "none"

    def _update_outdoor_unavailable_notification(self, settings: dict) -> None:
        """Track consecutive cycles without a valid outdoor temperature.

        After OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES (default 60 ≈ 30 min) raise a
        single HA persistent notification informing the user that EKF training
        is paused. The notification clears as soon as a valid outdoor source
        returns. Suppressed entirely when the user disables it via the
        ``outdoor_unavailable_notify`` global setting.
        """
        if self.outdoor_temp_effective is not None:
            self._outdoor_unavailable_cycles = 0
            if self._outdoor_warning_sent:
                self._outdoor_warning_sent = False
                async_dismiss_notification(self.hass, OUTDOOR_UNAVAILABLE_NOTIFICATION_ID)
            return

        self._outdoor_unavailable_cycles += 1

        if self._outdoor_warning_sent:
            return
        if self._outdoor_unavailable_cycles < OUTDOOR_UNAVAILABLE_NOTIFY_CYCLES:
            return
        if not settings.get("outdoor_unavailable_notify", True):
            return

        sensor_id = settings.get("outdoor_temp_sensor") or "(not configured)"
        weather_eid = settings.get("weather_entity") or "(not configured)"
        message = (
            "RoomMind cannot read an outdoor temperature. Thermal model "
            "learning is paused for all rooms until a valid source returns.\n\n"
            f"• Outdoor sensor: `{sensor_id}`\n"
            f"• Weather entity: `{weather_eid}`\n\n"
            "Check that the sensor is online or configure a weather entity in "
            "Settings → Outdoor."
        )
        _LOGGER.warning(
            "Outdoor temperature unavailable for %d cycles — EKF learning paused",
            self._outdoor_unavailable_cycles,
        )
        async_create_notification(
            self.hass,
            message,
            title="RoomMind: outdoor temperature unavailable",
            notification_id=OUTDOOR_UNAVAILABLE_NOTIFICATION_ID,
        )
        self._outdoor_warning_sent = True

    async def _evaluate_mold_risk(
        self,
        area_id: str,
        current_temp: float | None,
        current_humidity: float | None,
        settings: dict,
        room: dict,
    ) -> tuple[str, float | None, bool, str | None, float | None, bool, str | None]:
        """Evaluate mold risk and select an automatic prevention strategy.

        Also whether the wall estimate is reliable (an outdoor temperature is known) and why prevention waits.
        """
        ac_modes: set[str] = set()
        for eid in get_ac_eids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is not None:
                ac_modes.update(state.attributes.get("hvac_modes", []) or [])
        automation_enabled = bool(
            settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)
        )
        dedicated = self._dehumidifier_manager.suppress_ac_dry(area_id)
        mold = await self._mold_manager.evaluate(
            area_id,
            _get_area_name(self.hass, area_id),
            current_temp,
            current_humidity,
            self.outdoor_temp_effective,
            settings,
            can_dry="dry" in ac_modes,
            can_dehumidifier=dedicated,
            # Quiet hours: mold drying (AC or dedicated unit) only for a serious risk.
            night_phase=night_phase(room, dt_util.now(), 0),
            # Raw contact state: an open window makes DRY pointless at once,
            # independent of the climate-pause delays.
            window_open=False if dedicated else self._is_window_open(room),
            f_rsi=float(room.get("mold_f_rsi", DEFAULT_MOLD_F_RSI) or DEFAULT_MOLD_F_RSI),
            exposure_hours=self._mold_exposure.get(area_id),
            outdoor_humidity=self.outdoor_humidity,
            automation_enabled=automation_enabled,
            celsius_delta_to_ha_fn=lambda d: celsius_delta_to_ha(self.hass, d),  # type: ignore[misc]
            ha_temp_unit_str_fn=lambda: ha_temp_unit_str(self.hass),  # type: ignore[misc]
        )
        return (
            mold.risk_level,
            mold.surface_rh,
            mold.prevention_active,
            mold.prevention_strategy,
            mold.dehumidify_target,
            mold.estimate_reliable,
            mold.prevention_reason,
        )

    async def _notify_window_open(
        self,
        area_id: str,
        window_open: bool,
        open_minutes: int | None,
        impact_c: float | None,
        settings: dict,
    ) -> None:
        """Send one actionable alert when a paused window remains open."""
        key = f"window_open_{area_id}"
        threshold = int(settings.get("window_open_notification_minutes", 0) or 0)
        if not window_open:
            self._window_notification_throttler.clear(key)
            dismiss_mold_notification(self.hass, area_id, "window_open")
            return
        if (
            threshold <= 0
            or not settings.get("mold_notifications_enabled", True)
            or open_minutes is None
            or open_minutes < threshold
            or not self._window_notification_throttler.should_send(key, 24 * 3600)
        ):
            return

        area_name = _get_area_name(self.hass, area_id)
        impact = f" Estimated temperature impact: {impact_c:+.1f}°C." if impact_c is not None else ""
        await async_send_mold_notification(
            self.hass,
            area_id,
            settings.get("mold_notification_targets", []),
            message=f"Window is still open in {area_name} after {open_minutes} minutes. Climate control is paused.{impact}",
            title="RoomMind: Window Open",
            tag_suffix="window_open",
        )
        self._window_notification_throttler.record_sent(key)

    async def _async_check_cold_rooms(self, rooms: dict[str, dict], settings: dict) -> None:
        """Report cold rooms and missing readings, whatever the heating is doing."""
        targets = settings.get("mold_notification_targets", [])
        for area_id, kind in self._cold_rooms.forget_except(rooms):
            dismiss_mold_notification(self.hass, area_id, kind)
        for area_id, room in rooms.items():
            try:
                threshold = float(room.get("cold_alert_temperature", DEFAULT_COLD_ALERT_TEMPERATURE) or 0)
                has_source = room.get("temperature_sensor") or room.get("devices")
                if room.get("is_outdoor") or not has_source or not settings.get("mold_notifications_enabled", True):
                    threshold = 0.0
                minutes = int(room.get("cold_alert_minutes", DEFAULT_COLD_ALERT_MINUTES))
                # Read here: the room's processing may have failed
                temp = self._read_room_sensors(room, area_id)[0]
                changes = self._cold_rooms.update(
                    area_id, temp, self._room_sensor_is_stale(room), threshold, minutes * 60
                )
                for kind, due in changes.items():
                    if not due:
                        dismiss_mold_notification(self.hass, area_id, kind)
                        continue
                    title, message = self._cold_room_text(area_id, kind, temp, threshold, minutes)
                    await async_send_mold_notification(
                        self.hass, area_id, targets, message=message, title=title, tag_suffix=kind
                    )
            except Exception:
                _LOGGER.exception("Room '%s': checking for the cold room alert failed", area_id)

    def _cold_room_text(
        self, area_id: str, kind: str, temp: float | None, threshold: float, minutes: int
    ) -> tuple[str, str]:
        """Title and message, Italian for Italian installs and English otherwise."""
        room = _get_room_display_name(self.hass, area_id)
        italian = str(self.hass.config.language or "").startswith("it")
        if kind == COLD and temp is not None:
            unit = ha_temp_unit_str(self.hass)
            now, limit = (f"{celsius_to_ha_temp(self.hass, value):.1f} {unit}" for value in (temp, threshold))
            if italian:
                return (
                    f"RoomMind: stanza fredda – {room}",
                    f"{now}, sotto {limit} da almeno {minutes} minuti. Controlla il riscaldamento. "
                    "Questo avviso non protegge dal gelo.",
                )
            return (
                f"RoomMind: cold room – {room}",
                f"{now}, below {limit} for at least {minutes} minutes. Check the heating. "
                "This alert is no frost protection.",
            )
        if italian:
            return (
                f"RoomMind: temperatura mancante – {room}",
                f"Nessuna temperatura valida da almeno {minutes} minuti: "
                "RoomMind non può accorgersi se la stanza si raffredda.",
            )
        return (
            f"RoomMind: no temperature – {room}",
            f"No usable temperature for at least {minutes} minutes: RoomMind cannot notice if the room gets cold.",
        )

    async def _async_check_boiler_alert(self, room_states: dict[str, dict], settings: dict, was_starting: bool) -> None:
        """One alert for the house while rooms wait for a boiler that does not come on."""
        boiler = self._boiler_manager
        minutes = float(settings.get("boiler_alert_minutes", DEFAULT_BOILER_ALERT_MINUTES))
        # A room does not count as waiting while its valves open for a start. The time goes on
        # through that, or the retries after a fault would restart it every few minutes.
        still = self._boiler_waiting & boiler.demand_rooms if was_starting else set()
        waiting = {area_id for area_id, state in room_states.items() if state.get("boiler_wait")} | still
        if (
            not settings.get("boiler_entity")
            or minutes <= 0
            or not settings.get("mold_notifications_enabled", True)
            or boiler.state == BoilerState.ON
        ):
            waiting = set()
        self._boiler_waiting = waiting
        house, kind = "_house", "boiler_stopped"
        try:
            due = self._boiler_alerts.follow(house, kind, bool(waiting), minutes * 60)
            if due is None:
                return
            if not due:
                dismiss_mold_notification(self.hass, house, kind)
                return
            title, message = self._boiler_alert_text(waiting, minutes)
            # The house may be empty: "only when home" would never let one through
            targets = [{**target, "notify_when": "always"} for target in settings.get("mold_notification_targets", [])]
            await async_send_mold_notification(self.hass, house, targets, message=message, title=title, tag_suffix=kind)
        except Exception:
            _LOGGER.exception("Checking the boiler alert failed")

    async def _async_check_boiler_idle(self, settings: dict) -> None:
        """One alert while the boiler thermostat is on and stays idle, also after its restart."""
        active = self._boiler_manager.stuck and settings.get("mold_notifications_enabled", True)
        house, kind = "_house", "boiler_idle"
        try:
            due = self._boiler_alerts.follow(house, kind, bool(active), 0)
            if due is None:
                return
            if not due:
                dismiss_mold_notification(self.hass, house, kind)
                return
            if str(self.hass.config.language or "").startswith("it"):
                title = "RoomMind: la caldaia non scalda"
                message = (
                    "Il termostato della caldaia è acceso ma resta fermo sotto la temperatura impostata, "
                    "anche dopo un riavvio. Controlla il termostato e la caldaia."
                )
            else:
                title = "RoomMind: boiler is not heating"
                message = (
                    "The boiler thermostat is on but stays idle below its setpoint, also after a restart. "
                    "Check the thermostat and the boiler."
                )
            targets = [{**target, "notify_when": "always"} for target in settings.get("mold_notification_targets", [])]
            await async_send_mold_notification(self.hass, house, targets, message=message, title=title, tag_suffix=kind)
        except Exception:
            _LOGGER.exception("Checking the idle boiler alert failed")

    def _boiler_alert_text(self, waiting: set[str], minutes: float) -> tuple[str, str]:
        """Title and message, Italian for Italian installs and English otherwise."""
        lang = 0 if str(self.hass.config.language or "").startswith("it") else 1
        info = self._boiler_manager.diagnostics()
        reason = info["wait_reason"] or ""
        if reason in ("", "starting") and info["last_fault_reason"]:
            reason = "fault"  # one more try after a fault: that is still why it is off
        rooms = ", ".join(sorted(_get_room_display_name(self.hass, area_id) for area_id in waiting))
        hours, rest = divmod(round(minutes), 60)
        if rest or not hours:
            time_text = (f"{round(minutes)} minuti", f"{round(minutes)} minutes")[lang]
        elif hours == 1:
            time_text = ("1 ora", "1 hour")[lang]
        else:
            time_text = (f"{hours} ore", f"{hours} hours")[lang]
        why = _BOILER_ALERT_REASONS.get(reason, ("sconosciuto", "unknown"))[lang]
        excluded = []
        for eid, status in info["support_candidates"].items():
            if status not in SUPPORT_USABLE_STATES:
                valve = self.hass.states.get(eid)
                name = valve.attributes.get("friendly_name", eid) if valve is not None else eid
                excluded.append(f"{name} ({_SUPPORT_REASONS.get(status, ('non utilizzabile', 'not usable'))[lang]})")
        support = ", ".join(excluded)
        if lang == 0:
            message = f"Aspettano calore da almeno {time_text}: {rooms}. Motivo: {why}."
            if support:
                message += f" Valvole di supporto: {support}."
            return "RoomMind: caldaia ferma", message
        message = f"Waiting for heat for at least {time_text}: {rooms}. Reason: {why}."
        if support:
            message += f" Support valves: {support}."
        return "RoomMind: boiler is not running", message

    async def _async_check_pet_alerts(
        self, rooms: dict[str, dict], room_states: dict[str, dict], settings: dict
    ) -> None:
        """Optional alerts while pets are alone at home: their priority rooms and their presence."""
        status = self.occupancy.status
        enabled = bool(
            status.pet_active
            and settings.get("pet_notifications_enabled", False)
            and settings.get("mold_notifications_enabled", True)
        )
        priority = {area_id: room for area_id, room in rooms.items() if room.get("pet_priority", False)}
        house = "_house"
        # Each time the pets are alone starts afresh
        for area_id, kind in self._pet_alerts.forget_except({house, *priority} if enabled else ()):
            dismiss_mold_notification(self.hass, area_id, kind)
        delay = float(settings.get("pet_alert_minutes", DEFAULT_PET_ALERT_MINUTES)) * 60
        try:
            unknown = enabled and status.pets_uncertain
            await self._async_pet_alert(house, "pet_presence", unknown, delay, settings, {})
            for area_id, room in priority.items():
                await self._async_check_pet_room(
                    area_id, room, room_states.get(area_id, {}), settings, delay, enabled=enabled
                )
        except Exception:
            _LOGGER.exception("Checking the pet alerts failed")

    async def _async_check_pet_room(
        self, area_id: str, room: dict, state: dict, settings: dict, delay: float, *, enabled: bool
    ) -> None:
        """One priority room: too cold, target out of reach, too warm, no reading, no device."""
        enabled = enabled and pet_targets_of(room, settings) is not None
        follows = enabled and state.get("target_reason") == TARGET_REASON_PETS
        temp = self._read_room_sensors(room, area_id)[0]
        readable = temp is not None and not self._room_sensor_is_stale(room)
        target = state.get("heat_target") if room.get("climate_mode") != CLIMATE_MODE_COOL_ONLY else None
        deviation = float(settings.get("pet_alert_deviation", DEFAULT_PET_ALERT_DEVIATION))
        limit = float(settings.get("pet_max_temperature") or 0)
        values = {"temp": temp, "target": target, "limit": limit, "minutes": delay / 60}

        def margin(kind: str, kelvin: float) -> float:
            """An active alert clears only past this."""
            return kelvin if self._pet_alerts.is_active(area_id, kind) else 0.0

        if readable and temp is not None or not enabled:
            # Without a usable reading nothing is known about the temperature: keep what there is
            gap = target - temp if follows and target is not None and temp is not None else -math.inf
            cold = gap > deviation - margin("pet_cold", 0.5)
            await self._async_pet_alert(area_id, "pet_cold", cold, delay, settings, values)
            heating = state.get("requested_mode") == MODE_HEATING
            stuck = not cold and heating and gap > 0.5 - margin("pet_stuck", 0.3)
            await self._async_pet_alert(
                area_id, "pet_stuck", stuck, delay * 4, settings, {**values, "minutes": delay / 15}
            )
            hot = enabled and limit > 0 and temp is not None and temp > limit - margin("pet_hot", 0.5)
            await self._async_pet_alert(area_id, "pet_hot", hot, delay, settings, values)
        await self._async_pet_alert(area_id, "pet_no_reading", enabled and not readable, delay, settings, values)
        devices = [self.hass.states.get(eid) for eid in get_all_entity_ids(room.get("devices", []))]
        usable = any(s is not None and s.state not in ("unavailable", "unknown") for s in devices)
        await self._async_pet_alert(
            area_id, "pet_no_source", enabled and bool(devices) and not usable, delay, settings, values
        )

    async def _async_pet_alert(
        self, area_id: str, kind: str, condition: bool, delay: float, settings: dict, values: dict[str, Any]
    ) -> None:
        due = self._pet_alerts.follow(area_id, kind, condition, delay)
        if due is None:
            return
        if not due:
            dismiss_mold_notification(self.hass, area_id, kind)
            return
        title, message = self._pet_alert_text(area_id, kind, values)
        # Sent while nobody is at home: "only when home" would never let one through
        targets = [{**target, "notify_when": "always"} for target in settings.get("mold_notification_targets", [])]
        await async_send_mold_notification(self.hass, area_id, targets, message=message, title=title, tag_suffix=kind)

    def _pet_alert_text(self, area_id: str, kind: str, values: dict[str, Any]) -> tuple[str, str]:
        """Title and message, Italian for Italian installs and English otherwise."""
        italian = str(self.hass.config.language or "").startswith("it")

        def shown(key: str) -> str:
            value = values.get(key)
            if value is None:
                return "–"
            return f"{celsius_to_ha_temp(self.hass, value):.1f} {ha_temp_unit_str(self.hass)}"

        minutes = round(values.get("minutes", 0))
        temp, target, limit = shown("temp"), shown("target"), shown("limit")
        texts = {
            "pet_presence": (
                ("animali: presenza non determinabile", "RoomMind non sa se gli animali sono in casa. Controlla le entità configurate."),
                ("pets: presence unknown", "RoomMind cannot tell whether the pets are at home. Check the configured entities."),
            ),
            "pet_cold": (
                ("animali: stanza fredda", f"{temp}, target {target}, da almeno {minutes} minuti. Controlla il riscaldamento."),
                ("pets: room is cold", f"{temp}, target {target}, for at least {minutes} minutes. Check the heating."),
            ),
            "pet_stuck": (
                ("animali: target non raggiunto", f"{temp}, target {target}: riscaldamento richiesto da {minutes} minuti."),
                ("pets: target not reached", f"{temp}, target {target}: heating asked for {minutes} minutes."),
            ),
            "pet_hot": (
                ("animali: stanza calda", f"{temp}, oltre {limit} da almeno {minutes} minuti."),
                ("pets: room is warm", f"{temp}, above {limit} for at least {minutes} minutes."),
            ),
            "pet_no_reading": (
                ("animali: temperatura mancante", f"Nessuna temperatura valida da almeno {minutes} minuti."),
                ("pets: no temperature", f"No usable temperature for at least {minutes} minutes."),
            ),
            "pet_no_source": (
                ("animali: nessun dispositivo disponibile", f"Nessun dispositivo di climatizzazione risponde da {minutes} minuti."),
                ("pets: no device available", f"No climate device has answered for {minutes} minutes."),
            ),
        }  # fmt: skip
        title, message = texts[kind][0 if italian else 1]
        room = "" if kind == "pet_presence" else f" – {_get_room_display_name(self.hass, area_id)}"
        return f"RoomMind: {title}{room}", message

    def _room_sensor_is_stale(self, room: dict) -> bool:
        """Whether the room's own sensor has not reported for hours."""
        sensor_id = room.get("temperature_sensor", "")
        state = self.hass.states.get(sensor_id) if sensor_id else None
        updated_at = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
        timestamp = updated_at.timestamp() if updated_at is not None else None
        return isinstance(timestamp, (int, float)) and (time.time() - timestamp) > SENSOR_STALE_REPAIR_DELAY

    def _estimate_window_recovery_minutes(
        self,
        area_id: str,
        current_temp: float | None,
        targets: TargetTemps,
        requested_mode: str,
    ) -> int | None:
        """Estimate time to return to the active target after closing a window."""
        if current_temp is None or self.outdoor_temp_effective is None:
            return None
        if requested_mode == MODE_HEATING:
            target, power, reaches_target = targets.heat, 1.0, lambda temp, goal: temp >= goal
        elif requested_mode == MODE_COOLING:
            target, power, reaches_target = targets.cool, -1.0, lambda temp, goal: temp <= goal
        else:
            return None
        if target is None or reaches_target(current_temp, target):
            return 0
        try:
            model = self._model_manager.get_model(area_id)
            q_active = model.Q_heat * power if power > 0 else -model.Q_cool
            for minutes in range(5, 181, 5):
                if reaches_target(model.predict(current_temp, self.outdoor_temp_effective, q_active, minutes), target):
                    return minutes
        except Exception:
            pass
        return None

    @asynccontextmanager
    async def async_manual_room_command(self, area_id: str) -> AsyncIterator[None]:
        """Give a canonical manual command ownership over the next apply."""
        self._manual_command_generations[area_id] = self._manual_command_generations.get(area_id, 0) + 1
        lock = self._room_command_locks.setdefault(area_id, asyncio.Lock())
        async with lock:
            try:
                yield
            finally:
                # Also invalidate a coordinator snapshot taken while this
                # command was waiting for or holding the room lock.
                self._manual_command_generations[area_id] += 1

    def prioritize_manual_request(self, area_id: str) -> None:
        """Let the room a person has just changed go first. Call after saving the change."""
        room = self.hass.data[DOMAIN]["store"].get_room(area_id)
        if room is not None:
            self._manual_starts[area_id] = (_manual_choice(room), time.monotonic())
            self._power_budget_manager.prioritize(area_id, _manual_choice(room))

    def _acs_below_start_margin(self, area_id: str, room: dict, gap: float) -> set[str]:
        """ACs that must wait because the room is not cold enough to start their idle group."""
        choice, requested_at = self._manual_starts.get(area_id, (None, 0.0))
        if choice == _manual_choice(room) and time.monotonic() - requested_at < MANUAL_START_SECONDS:
            return set()
        waiting: set[str] = set()
        for eid in get_ac_eids(room.get("devices", [])):
            margin = self._compressor_manager.start_margin(eid)
            if margin is None or gap >= margin - 1e-6:
                continue
            members, active = self._compressor_manager.group_members(eid)
            # Tracked members too: a device may report its start late
            if not active and not any(is_compressor_active(self.hass.states.get(member)) for member in members):
                waiting.add(eid)
        return waiting

    def _may_modulate(
        self, area_id: str, room: dict, entity_id: str, gap: float | None, can_heat: bool, hvac_mode: str | None
    ) -> bool:
        """Whether an AC whose room is warm enough may run on gently (off unless its group allows it).

        Windows, switched-off rooms and suspended ACs never get here. *gap* is how much the
        room is below its target. A room waiting for power goes first, and an AC that is
        off is never turned on.
        """
        state = self.hass.states.get(entity_id)
        if state is None or state.state != "heat" or entity_id not in get_ac_eids(room.get("devices", [])):
            return False
        if not can_heat or hvac_mode not in (None, "heat") or gap is None:
            return False
        if not -HOLD_OVERSHOOT_MARGIN + 1e-6 < gap <= BANGBANG_HEAT_HYSTERESIS + 1e-6:
            return False
        outdoor = self.outdoor_temp_effective
        if (
            room.get("heat_source_orchestration", False)
            and outdoor is not None
            and outdoor < room.get("heat_source_ac_min_outdoor", DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR)
        ):
            return False
        if any(other.get("power_budget_reason") for key, other in self.rooms.items() if key != area_id):
            return False
        return self._compressor_manager.keep_modulating(entity_id)

    async def async_set_heat_source(
        self, mode: str, area_id: str | None = None, minutes: float | None = None
    ) -> dict[str, Any]:
        """Store a person's heat source choice for the house (*area_id* None) or one room.

        *minutes* None takes the default time from the settings, 0 keeps it until changed.
        """
        store = self.hass.data[DOMAIN]["store"]
        if minutes is None:
            minutes = float(store.get_settings().get("heat_source_choice_minutes", HEAT_SOURCE_CHOICE_MINUTES))
        if mode not in (*HEAT_SOURCE_MODES, FOLLOW_HOUSE) or (area_id is None and mode == FOLLOW_HOUSE):
            raise ServiceValidationError(f"{mode} is not a heat source choice here")
        entry = choose(mode, minutes, time.time())
        if area_id is None:
            await store.async_save_settings({HEAT_SOURCE_CHOICE: entry})
        else:
            if store.get_room(area_id) is None:
                raise ServiceValidationError(f"{area_id} is not a RoomMind room")
            await store.async_update_room(area_id, {HEAT_SOURCE_CHOICE: entry})
        self.async_update_listeners()
        await self.async_request_refresh()
        return entry

    async def _async_shed_overload(self, rooms: dict[str, dict], settings: dict) -> None:
        """Above the supply limit for two readings in a row: switch off the AC or automatic dehumidifier
        that started last.

        The budget only admits starts, and the meter or a device can show a start late, so the
        house can still end up above the limit. One load per confirmed overload, then new readings
        are needed. It is held off for a few minutes even within its minimum run: a tripped
        meter switches off everything.
        """
        budget = self._power_budget_manager
        if (
            not settings.get("power_budget_enabled", False)
            or not settings.get("power_overload_shedding", True)
            or not budget.overload_confirmed()
        ):
            return
        running = [
            (self.hass.states.get(eid).last_changed.timestamp(), eid)
            for room in rooms.values()
            for eid in get_ac_eids(room.get("devices", []))
            if not is_held(eid) and is_compressor_active(self.hass.states.get(eid))
        ]
        # Automatic dehumidifier runs (mold ones too), chosen and stopped under the lock with the current
        # HA state: no laundry run may start in between, and the last cycle's state may be stale.
        async with self._dehumidifier_manager.lock:
            running += self._dehumidifier_manager.sheddable()
            if not running:
                return
            newest = max(running)[1]
            budget.note_shed()
            _LOGGER.warning("House above its power limit (%s W): switching off %s", budget.house_load, newest)
            if newest in self._dehumidifier_manager.devices:
                await self._dehumidifier_manager.shed(newest, OVERLOAD_HOLD_SECONDS)
        if newest not in self._dehumidifier_manager.devices:
            await self._async_hold_for_overload(newest)
        state = self.hass.states.get(newest)
        name = (state.attributes.get("friendly_name") if state is not None else None) or newest
        italian = str(self.hass.config.language or "").startswith("it")
        load = round(budget.house_load or 0)
        if italian:
            title = "RoomMind: sovraccarico elettrico"
            message = f"La casa assorbiva {load} W, oltre il limite. Ho spento {name} per qualche minuto."
        else:
            title = "RoomMind: power overload"
            message = f"The house drew {load} W, above its limit. {name} is switched off for a few minutes."
        try:
            await async_send_mold_notification(
                self.hass,
                "power",
                settings.get("mold_notification_targets", []),
                message=message,
                title=title,
                tag_suffix="overload",
            )
        except Exception:
            _LOGGER.warning("Sending the overload notice failed", exc_info=True)

    async def _async_hold_for_overload(self, newest: str) -> None:
        """Hold an AC off for a few minutes, even within its minimum run."""
        self._device_holds.suspend(
            newest,
            "roommind",
            "overload",
            min_duration=OVERLOAD_HOLD_SECONDS,
            expires_in=OVERLOAD_HOLD_SECONDS,
            urgent=True,
            allow_fallback=False,
            heat_source=self._heat_source_states.get(self._ac_area(newest) or ""),
            now=time.time(),
        )
        self._hold_stops[newest] = _HoldStop()
        await self._async_save_holds()
        await self._async_stop_held(newest, urgent=True)

    def _apply_power_wait_fallback(
        self,
        area_id: str,
        settings: dict,
        mode: str,
        choice: str,
        plan: Any,
        power_fraction: float,
        held_acs: set[str],
        strategy: StrategyPolicy = STRATEGY_AUTO,
    ) -> bool:
        """Keep a room's power-wait radiators until its AC really runs. True while the AC still waits.

        Ending it when power came back once let the radiators close while the AC could not start
        (group minimum off), and the boiler stopped after 2 minutes. The AC gets its turn after the
        source switch time, through the normal admission; the radiators close only once it runs and
        no boiler run is starting or younger than its minimum run.
        """
        state = self._power_wait_fallback.get(area_id)
        if state is None:
            return False
        radiators = [c for c in plan.commands if c.device_type == "thermostat"] if plan is not None else []
        if (
            mode != MODE_HEATING
            or not radiators
            or choice != state["choice"]
            or choice == "ac"
            or state.get("strategy", "auto") != strategy.strategy
            or not self._strategy_allows_power_wait(strategy)
            or (strategy.active and plan.active_sources == "none")
        ):
            # No heat needed, or a person's new choice or the room's strategy: it decides from now on
            del self._power_wait_fallback[area_id]
            return False
        acs = [c for c in plan.commands if c.device_type == "ac" and c.entity_id not in held_acs]
        wanted = [c for c in acs if c.active]  # The normal routing chose the AC
        # Only a chosen head heating hands back: a remote DRY or COOL start is not this room's heat
        ac_on = any(
            (shown := self.hass.states.get(c.entity_id)) is not None
            and shown.state in ("heat", "heat_cool", "auto")
            and is_compressor_active(shown)
            for c in wanted
        )
        min_run = float(settings.get("boiler_min_run_minutes", DEFAULT_BOILER_MIN_RUN_MINUTES)) * 60
        boiler_needs_them = bool(settings.get("boiler_entity")) and self._boiler_manager.radiators_must_stay(
            area_id, min_run
        )
        if ac_on and not boiler_needs_them:
            # Handed back: the normal plan applies, radiators included if it still wants both
            del self._power_wait_fallback[area_id]
            if plan.active_sources == "secondary":
                if not strategy.active:  # this history belongs to the automatic routing
                    self._last_heat_source[area_id] = ("secondary", time.monotonic())
            return False
        min_switch = 60 * float(settings.get("heat_source_min_switch_minutes", DEFAULT_HEAT_SOURCE_MIN_SWITCH_MINUTES))
        try_ac = ac_on or (
            bool(wanted)
            and time.monotonic() - state["since"] >= min_switch
            and all(
                self._compressor_manager.check_can_activate(c.entity_id)
                and self._compressor_manager.get_enforced_action(c.entity_id) != "cool"
                for c in wanted
            )
        )
        for command in radiators:
            command.active, command.power_fraction, command.reason = True, power_fraction, "power_wait"
        for command in acs:
            command.active = try_ac and command in wanted
            command.power_fraction = power_fraction if command.active else 0.0
            command.reason = "power_wait"
        # Both while the AC takes over: the outdoor unit gets heat demand, the boiler keeps it too
        plan.active_sources = "both" if try_ac else "primary"
        plan.reason = "power_wait"
        self._heat_source_states[area_id] = plan.active_sources
        return not try_ac

    def _route_by_strategy(
        self,
        area_id: str,
        room: dict,
        settings: dict,
        strategy: StrategyPolicy,
        plan: HeatSourcePlan | None,
        held_acs: set[str],
        power_fraction: float,
        ac_allowed: bool,
        target_heat: float | None = None,
    ) -> HeatSourcePlan:
        """Route a standard plan by the room's strategy (see utils/heat_source_strategy.py).

        Devices the routing left out but that answer get an explicit park, so a head that was
        heating when the outdoor temperature crossed its limit really stops. Without a plan
        (no temperature) nothing heats: the all-devices path would use a forbidden source.
        """
        devices = room.get("devices", [])
        if plan is None:
            plan = HeatSourcePlan(commands=[], active_sources="none", reason="waiting_for_data")

        def answers(eid: str) -> bool:
            shown = self.hass.states.get(eid)
            return shown is not None and shown.state not in ("unavailable", "unknown")

        listed = {command.entity_id for command in plan.commands}
        parked: set[str] = set()
        for device_type, role, eids, ready in (
            ("ac", "secondary", get_ac_eids(devices), lambda eid: ac_can_heat(self.hass, eid)),
            ("thermostat", "primary", get_trv_eids(devices), answers),
        ):
            for eid in eids:
                if eid not in listed and ready(eid):
                    plan.commands.append(DeviceCommand(eid, role, device_type, False, 0.0, plan.reason))
                    parked.add(eid)
        if plan.reason == "waiting_for_data":
            return plan
        since = self._strategy_unusable_since.get(area_id)
        min_run = float(settings.get("boiler_min_run_minutes", DEFAULT_BOILER_MIN_RUN_MINUTES)) * 60
        reason = route(
            plan,
            strategy,
            power_fraction=power_fraction,
            ac_allowed=ac_allowed,
            unusable=held_acs | parked,
            grace_over=since is not None and time.monotonic() - since[1] >= UNAVAILABLE_GRACE_SECONDS,
            hold_radiators=self._strategy_fallback.get(area_id) == strategy.strategy
            and bool(settings.get("boiler_entity"))
            and self._boiler_manager.radiators_must_stay(area_id, min_run),
            insufficient=strategy.allows("response") and self._preferred_insufficient(area_id, strategy, target_heat),
        )
        if reason is None:
            return plan  # Nothing to heat: the return trip keeps its state
        if strategy.preferred == "ac" and reason in (
            "fallback_outdoor_limit",
            "fallback_device_unavailable",
            "fallback_hold_boiler_min_run",
            "fallback_insufficient_response",
        ):
            self._strategy_fallback[area_id] = strategy.strategy
        else:
            self._strategy_fallback.pop(area_id, None)
        return plan

    def _heat_source_response(self, area_id: str, room: dict) -> dict | None:
        """What the room knows about each source's heat (P1); None without both kinds.

        Per source "ok" (known and used), "learning" or "no_data". ``insufficient`` names the
        strategy's preferred source while it is judged unable to reach the target;
        ``evidence`` is "insufficient_learning_evidence" while the response fallback is on
        but that source is not known well enough to judge.
        """
        devices = room.get("devices", [])
        if not get_trv_eids(devices) or not get_ac_eids(devices):
            return None
        estimator = self._model_manager._estimators.get(area_id)
        result: dict[str, str | None] = {}
        for source in ("radiators", "ac"):
            if self._model_manager.known_source_rate(area_id, source) is not None:
                result[source] = "ok"
                continue
            estimate = estimator.source_estimate(source) if estimator is not None else None
            # Known apart but the room's model is not good enough yet: still learning
            result[source] = "learning" if estimate is not None and estimate.status != "no_data" else "no_data"
        strategy = (
            strategy_policy(room) if self._heat_source_strategies.get(area_id, "auto") != "auto" else STRATEGY_AUTO
        )
        preferred = {"ac": "ac", "thermostat": "radiators"}.get(strategy.preferred or "")
        since = self._insufficient_since.get(area_id)
        held = since is not None and time.monotonic() - since < SOURCE_RESPONSE_HOLD_MINUTES * 60
        # Only while the fallback that acts on it is on: a verdict left from before is no news
        result["insufficient"] = preferred if preferred and held and "response" in strategy.fallbacks else None
        result["evidence"] = (
            "insufficient_learning_evidence"
            if preferred and "response" in strategy.fallbacks and result[preferred] != "ok"
            else None
        )
        return result

    def _preferred_insufficient(self, area_id: str, strategy: StrategyPolicy, target_heat: float | None) -> bool:
        """Whether the strategy's preferred source, as learned, cannot reach the target alone (P1).

        Even its optimistic hold (rate + 2 std at full output, over the room's loss) stays below
        the target. Only a known rate counts (see RoomModelManager.known_source_rate); a verdict
        lasts SOURCE_RESPONSE_HOLD_MINUTES past its last sighting, so it does not flap at the edge.
        """
        source = "ac" if strategy.preferred == "ac" else "radiators"
        known = self._model_manager.known_source_rate(area_id, source)
        outdoor = self.outdoor_temp_effective
        now = time.monotonic()
        verdict = False
        if known is not None and outdoor is not None and target_heat is not None:
            alpha = self._model_manager.get_model(area_id).U
            verdict = alpha > 0 and (
                outdoor + (known.rate + 2 * known.std) / alpha < target_heat - SOURCE_RESPONSE_TARGET_MARGIN_K
            )
        if verdict:
            self._insufficient_since[area_id] = now  # held from the last time it was seen
            return True
        since = self._insufficient_since.get(area_id)
        if since is not None and now - since < SOURCE_RESPONSE_HOLD_MINUTES * 60:
            return True
        self._insufficient_since.pop(area_id, None)
        return False

    def _track_preferred_outage(self, area_id: str, room: dict, strategy: StrategyPolicy, held: set[str]) -> None:
        """Run the outage clock of the strategy's preferred devices, every cycle and in every mode.

        It follows the devices themselves (answering, able to heat, not suspended), not the
        routing result, so a recovery while the room is idle ends the outage too.
        """
        if not strategy.active:
            self._strategy_unusable_since.pop(area_id, None)
            return
        devices = room.get("devices", [])
        if strategy.preferred == "ac":
            ready = any(eid not in held and ac_can_heat(self.hass, eid) for eid in get_ac_eids(devices))
        else:
            ready = any(
                (shown := self.hass.states.get(eid)) is not None and shown.state not in ("unavailable", "unknown")
                for eid in get_trv_eids(devices)
            )
        if ready:
            self._strategy_unusable_since.pop(area_id, None)
        else:
            self._strategy_unusable_since.setdefault(area_id, (strategy.strategy, time.monotonic()))

    @staticmethod
    def _strategy_allows_power_wait(strategy: StrategyPolicy) -> bool:
        """Whether radiators may heat while the room's AC waits for power."""
        return strategy.preferred != "ac" or strategy.allows("power")

    def _waited_for_power(self, area_id: str, settings: dict) -> bool:
        """Whether the room's AC has waited for power at least as long as set (0 = never)."""
        minutes = float(settings.get("power_wait_radiator_minutes", 0) or 0)
        since = self.rooms.get(area_id, {}).get("power_budget_waiting_since")
        return minutes > 0 and since is not None and time.time() - since >= minutes * 60

    def _room_power_limit(self, area_id: str) -> tuple[float, list[str]] | None:
        """The lowest power limit among the groups of the room's ACs, with that group's members."""
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        limits = [
            limit
            for eid in get_ac_eids(room.get("devices", []))
            if (limit := self._compressor_manager.power_limit(eid)) is not None
        ]
        return min(limits, key=lambda limit: limit[0]) if limits else None

    def _ac_budget_w(self, area_id: str, mode: str, nominal_w: float) -> float:
        """Power to reserve for the room's ACs: their estimate, at most their outdoor unit's limit.

        Reservations add up. One blackout came from assuming that units on one outdoor unit
        draw no more together than the limit: three of them drew about 3.5 kW. The rise the
        house meter showed at the room's own starts (heating) is a floor no limit lowers.
        """
        watts = self._energy_manager.budget_power_w(area_id, mode, nominal_w)
        limit = self._room_power_limit(area_id)
        if limit is not None and watts > 0:
            watts = min(watts, limit[0])
        measured = self._start_power.estimate(area_id) if mode == "heating" else None
        # What the house meter showed at its starts is never cut: the AC's own reading can be far too low
        return max(watts, measured * START_POWER_MARGIN) if measured is not None else watts

    def _ac_start_budget_w(self, area_id: str, mode: str, nominal_w: float) -> float:
        """Power a new start of the room's AC reserves: less when it joins a steadily running outdoor unit.

        A head joining a settled run added about 0.5-0.7 kW on the meter, a cold start about 2 kW.
        Only single-head rooms; anything else, or a peer not yet settled, pays the solo price.
        """
        solo = self._ac_budget_w(area_id, mode, nominal_w)
        if mode != "heating":
            return solo
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        acs = get_ac_eids(room.get("devices", []))
        if len(acs) != 1 or not self._settled_peers(acs[0]):
            return solo
        learned = self._start_power.estimate(f"{area_id}:join")
        if learned is not None:
            return learned * START_POWER_MARGIN
        # shortcut: a fixed share of a solo start until three joins are measured
        return max(JOIN_MIN_W, JOIN_FALLBACK_FRACTION * solo) if solo > 0 else 0.0

    def _settled_peers(self, entity_id: str) -> set[str]:
        """Other members of the entity's group that have shown a running compressor long enough."""
        members, _ = self._compressor_manager.group_members(entity_id)
        for eid in members:
            if eid != entity_id and eid in self._ac_running_since and not self._shows_running(eid):
                del self._ac_running_since[eid]  # The run broke off: settling starts again
        now = time.monotonic()
        return {
            eid
            for eid in members
            if eid != entity_id
            and (since := self._ac_running_since.get(eid)) is not None
            and now - since >= SETTLED_RUN_SECONDS
            # Checked again now: it may have stopped, or idled in heat, since this cycle observed it
            and not self._compressor_manager.is_stopping(eid)
        }

    def _shows_running(self, entity_id: str) -> bool:
        """Running evidence now: its action, or its room's fresh power reading of it."""
        room = self.hass.data[DOMAIN]["store"].get_room(self._head_area.get(entity_id, "")) or {}
        _, _, powers = self._energy_manager.read_power_breakdown(room) if room else (0.0, 0, {})
        return self._has_running_evidence(self.hass.states.get(entity_id), powers.get(entity_id))

    @staticmethod
    def _has_running_evidence(state: Any, power_w: float | None) -> bool:
        """A compressor mode and proof that it runs: its action, or a fresh power reading of a running unit."""
        if state is None or state.state not in ("heat", "cool", "heat_cool", "auto", "dry"):
            return False
        action = state.attributes.get("hvac_action")
        if action is not None:
            return action in ("heating", "cooling", "drying")
        return power_w is not None and power_w >= HEAD_OFFSET_RUNNING_W

    def _observe_ac_heads(self, rooms: dict[str, dict]) -> None:
        """Before any start: what each AC shows. Starts made outside RoomMind count as starts too."""
        now = time.monotonic()
        compressor = self._compressor_manager
        self._head_area = {}
        observed: list[tuple[str, Any, float | None]] = []
        for area_id, room in rooms.items():
            acs = get_ac_eids(room.get("devices", []))
            _, _, powers = self._energy_manager.read_power_breakdown(room) if acs else (0.0, 0, {})
            for eid in acs:
                self._head_area[eid] = area_id
                observed.append((eid, self.hass.states.get(eid), powers.get(eid)))
        # Group members no processed room has (another integration's room, a removed one) count too
        seen = {eid for eid, _, _ in observed}
        roomless: set[str] = set()
        for group in compressor.get_groups().values():
            for eid in group.members:
                if eid not in seen:
                    seen.add(eid)
                    roomless.add(eid)
                    observed.append((eid, self.hass.states.get(eid), None))
        # A head no longer observed starts over: its old run is no proof after a gap
        for history in (self._ac_running_since, self._ac_was_active):
            for eid in set(history) - seen:
                del history[eid]
        # After a restart, units already running hold their slots (not settled yet)
        compressor.seed_running({eid for eid, state, _ in observed if is_compressor_active(state)})
        for eid, state, power_w in observed:
            known = state is not None and state.state not in ("unknown", "unavailable")
            active = is_compressor_active(state)
            if known and active and self._ac_was_active.get(eid) is False:
                if not activated_since(eid, now - CLAIM_SETTLE_SECONDS):
                    # A remote start: the next start still waits for the meter, no rise is learned
                    self._power_budget_manager.note_start(self._head_area.get(eid, eid), eid)
                    self._start_power.spoil_open(now)
            if known and not active:
                self._start_dispatched.pop(eid, None)  # Seen off: a later command is a new start
            if known:
                self._ac_was_active[eid] = active
            if self._has_running_evidence(state, power_w):
                self._ac_running_since.setdefault(eid, now)
            else:
                self._ac_running_since.pop(eid, None)
            compressor.observe(eid, known, active, self._stopped_at(state) if known and not active else None)
            if (
                eid in roomless
                and known
                and not active
                and not compressor.has_claim(eid)
                and not compressor.recently_started(eid, COMPRESSOR_STATE_SETTLE_SECONDS)
            ):
                self._stop_member(eid)  # No room's processing will release it; a fresh start may still lag
        self._start_power.peers_running(
            {eid for eid, since in self._ac_running_since.items() if now - since >= SETTLED_RUN_SECONDS}
        )

    def _track_member(self, entity_id: str, active: bool) -> None:
        if active:
            self._compressor_manager.update_member(entity_id, True)
        else:
            self._stop_member(entity_id)

    def _stop_member(self, entity_id: str) -> None:
        """Left or commanded off: its group slot is freed only once a known state shows it off."""
        # A later command for it is a new start, and it is no peer to join
        self._start_dispatched.pop(entity_id, None)
        self._ac_running_since.pop(entity_id, None)
        state = self.hass.states.get(entity_id)
        known = state is not None and state.state not in ("unknown", "unavailable")
        confirmed = known and not is_compressor_active(state)
        self._compressor_manager.stop_member(entity_id, confirmed, self._stopped_at(state) if confirmed else None)

    @staticmethod
    def _stopped_at(state: Any) -> float | None:
        """When the device turned off (monotonic), from its own state time."""
        changed = getattr(state, "last_changed", None)
        if not isinstance(changed, datetime):
            return None
        return float(time.monotonic() - max(0.0, (dt_util.utcnow() - changed.astimezone(UTC)).total_seconds()))

    def _capacity_tier(self, area_id: str, room: dict) -> dict[str, Any]:
        """The room's place when rooms compete for AC slots and power: configured, then aged.

        "high" while the room's priority entity (a schedule, input_boolean or binary_sensor) is
        on; an unavailable or missing entity leaves the configured priority. Waiting rooms move
        up one tier per CAPACITY_AGING_STEP_MINUTES, up to above "high".
        """
        configured = room.get("capacity_priority", "normal")
        base = CAPACITY_PRIORITY_TIERS.get(configured, CAPACITY_PRIORITY_TIERS["normal"])
        reason = "configured" if configured != "normal" else "none"
        entity = room.get("capacity_priority_entity") or ""
        state = self.hass.states.get(entity) if entity else None
        if state is not None and state.state == "on" and base < CAPACITY_PRIORITY_TIERS["high"]:
            base, reason = CAPACITY_PRIORITY_TIERS["high"], "schedule"
        if (
            room.get("pet_priority", False)
            and base < CAPACITY_PRIORITY_TIERS["high"]
            and self.rooms.get(area_id, {}).get("target_reason") == TARGET_REASON_PETS
        ):
            base, reason = CAPACITY_PRIORITY_TIERS["high"], "pets"
        since = self._capacity_waiting_since.get(area_id)
        waited = max(0.0, time.monotonic() - since) / 60 if since is not None else 0.0
        effective = min(CAPACITY_TIER_MAX, base + int(waited // CAPACITY_AGING_STEP_MINUTES))
        if effective > base:
            reason = "aging"
        return {"base": base, "effective": effective, "waiting_minutes": round(waited), "reason": reason}

    def _cap_only(self, area_id: str, room: dict, state: dict) -> str | None:
        """ "cap_only" while the group's most active heads hold the room and the power would let it start."""
        if state.get("compressor_protection_reason") != "max_active":
            return None
        mode = "cooling" if state.get("commanded_mode") == MODE_COOLING else "heating"
        watts = self._ac_start_budget_w(area_id, mode, float(room.get("heat_pump_power_watts", 0) or 0))
        return "cap_only" if self._power_budget_manager.would_admit(area_id, watts) else None

    def _note_capacity_wait(self, area_id: str, state: dict) -> None:
        """Start, keep or end the room's wait for AC capacity (only the group cap or too little power)."""
        now = time.monotonic()
        held = state.get("compressor_protection_reason") == "max_active" or (
            state.get("power_budget_reason") == "insufficient_power"
        )
        if held:
            self._capacity_waiting_since.setdefault(area_id, now)
            self._capacity_quiet_since.pop(area_id, None)
            return
        if area_id not in self._capacity_waiting_since:
            return
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        if any(is_compressor_active(self.hass.states.get(eid)) for eid in get_ac_eids(room.get("devices", []))):
            # It got its AC: the wait is over
            self._capacity_waiting_since.pop(area_id, None)
            self._capacity_quiet_since.pop(area_id, None)
            return
        quiet = self._capacity_quiet_since.setdefault(area_id, now)
        if now - quiet >= CAPACITY_WAIT_GRACE_MINUTES * 60:
            self._capacity_waiting_since.pop(area_id, None)
            self._capacity_quiet_since.pop(area_id, None)

    def _gate_start(self, service: str, data: dict[str, Any]) -> bool:
        """Asked right before every climate command: may a command that can start a compressor go out?

        The last check of a start, and where it takes its group slot and its turn: the decision
        sites only validated it. A mode and the setpoint that carries it pass as one start.
        """
        eid = data.get("entity_id")
        if not isinstance(eid, str) or eid not in self._head_area:
            return True
        area_id = self._head_area[eid]
        budget = self._power_budget_manager
        head = self._budget_head(area_id, eid)
        restart = self._restart_intents.get(eid)
        if restart is not None and service == "set_temperature":
            # A head-offset rise restarts a paused compressor: admitted when the setpoint goes out
            del self._restart_intents[eid]
            if budget.stagger_reason(area_id, head) is not None:
                self._head_offsets.rollback(eid, restart[1])
                return False
            if not self._reserve_start(area_id, "heat", restart=True, entity_id=head):
                self._head_offsets.rollback(eid, restart[1])
                return False
            budget.note_start(area_id, head)
            self._start_power.spoil_open(time.monotonic())
            return True
        now = time.monotonic()
        if (
            service == "set_temperature"
            and now - self._start_dispatched.get(eid, -math.inf) >= CLAIM_SETTLE_SECONDS
            and self._is_paused_head_rise(eid, area_id, data)
        ):
            # A higher setpoint restarts a paused compressor: one restart per meter reading, as a
            # start. shortcut: stagger only, not reserved; its watts are not held for later starts
            if budget.stagger_reason(area_id, head) is not None:
                _LOGGER.debug("Setpoint rise of paused '%s' held back: start_in_progress", eid)
                self._boiler_standin_acs.get(area_id, set()).discard(eid)
                return False
            budget.note_start(area_id, head)
            self._start_power.spoil_open(now)
            return True
        if data.get("hvac_mode") in (None, "off", "fan_only") or is_compressor_active(self.hass.states.get(eid)):
            return True
        if now - self._start_dispatched.get(eid, -math.inf) < CLAIM_SETTLE_SECONDS:
            return True  # The same start: its mode went out already
        reason = self._compressor_manager.activation_block_reason(eid) or budget.stagger_reason(area_id, head)
        # restart: this head is off, so another running head of the room does not cover its start
        if reason is None and not self._reserve_start(area_id, str(data["hvac_mode"]), restart=True, entity_id=head):
            reason = budget.denial(area_id) or "insufficient_power"
        if reason is not None:
            _LOGGER.debug("Start of '%s' held back at its command: %s", eid, reason)
            # Not running for the boiler either: its group does not count it as demand
            self._boiler_standin_acs.get(area_id, set()).discard(eid)
            return False
        self._compressor_manager.dispatch(eid, area_id)
        budget.note_start(area_id, head)
        self._start_dispatched[eid] = now
        # A start the cycle may not attribute (manual, between cycles): no open rise is learned
        self._start_power.spoil_open(now)
        return True

    def _is_paused_head_rise(self, eid: str, area_id: str, data: dict[str, Any]) -> bool:
        """A setpoint rise on a head in heat that shows it is not running (its action or its power)."""
        state = self.hass.states.get(eid)
        if state is None or state.state != "heat" or data.get("hvac_mode") not in (None, state.state):
            return False
        if "target_temp_low" in data or "target_temp_high" in data:
            return False
        try:
            if float(data["temperature"]) <= float(state.attributes["temperature"]):
                return False
        except (KeyError, TypeError, ValueError):
            return False
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        power = self._energy_manager.read_power_breakdown(room)[2].get(eid) if room else None
        if state.attributes.get("hvac_action") is None and power is None:
            return False  # No evidence either way: as before
        return not self._has_running_evidence(state, power)

    def _budget_head(self, area_id: str, eid: str) -> str | None:
        """The head as the budget knows it: only rooms with several AC heads reserve per head."""
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        return eid if len(get_ac_eids(room.get("devices", []))) > 1 else None

    def _reserve_start(
        self, area_id: str, hvac_mode: str, *, restart: bool = False, entity_id: str | None = None
    ) -> bool:
        """At the command: the start's watts are reserved until the meter shows it.

        A grant taken earlier may be gone (a new cycle began while a manual start waited), and
        the watts may have fallen since: then it is asked for again, against the last reading.
        """
        budget = self._power_budget_manager
        # Always asked again: an earlier grant or start of the room does not cover this one
        room = self.hass.data[DOMAIN]["store"].get_room(area_id) or {}
        mode = {"cool": "cooling", "dry": "dry"}.get(hvac_mode, "heating")
        # Priced now: a join granted earlier pays the solo price if its peer stopped running since
        watts = self._ac_start_budget_w(area_id, mode, float(room.get("heat_pump_power_watts", 0) or 0))
        granted = budget.granted(area_id)
        if granted is not None:
            watts = max(watts, granted)  # Never below what its decision site set
        if not budget.request_heat_pump(area_id, watts, False, restart=restart, entity_id=entity_id):
            return False
        budget.start(area_id, entity_id)
        return True

    def _discard_restart_intents(self, room: dict) -> None:
        """A rise whose setpoint was never sent is undone, so no later write uses it unadmitted."""
        for eid in get_ac_eids(room.get("devices", [])):
            intent = self._restart_intents.pop(eid, None)
            if intent is not None:
                self._head_offsets.rollback(eid, intent[1])

    def _update_manual_priority(self, area_id: str, room: dict, state: dict | None) -> None:
        """After processing, keep a request in front only while the room needs it.

        It holds back other starts only while power is all that its AC waits for.
        """
        budget = self._power_budget_manager
        if budget.priority_choice(area_id) != _manual_choice(room):
            return  # None, or newer than this cycle's snapshot
        # A failed room, an open window or a missing temperature says nothing about the need
        ready = (
            state is not None
            and state.get("current_temp") is not None
            and not state.get("window_open")
            and not state.get("window_pending")
        )
        if ready and state is not None and state.get("requested_mode", MODE_IDLE) == MODE_IDLE:
            budget.release_priority(area_id)
            return
        controlled = self._live_climate_control_active() and room.get("climate_control_enabled", True)
        can_start = controlled and any(
            not is_held(eid)
            and (ac := self.hass.states.get(eid)) is not None
            and ac.state not in ("unknown", "unavailable")
            and self._compressor_manager.check_can_activate(eid)
            for eid in get_ac_eids(room.get("devices", []))
        )
        # Without an estimate, the AC cannot start however much power is free
        refused = budget.denial(area_id) not in (None, "estimate_missing")
        budget.set_priority_waiting(area_id, ready and can_start and refused)

    def _ac_area(self, entity_id: str) -> str | None:
        """Room that has *entity_id* configured as an AC."""
        for area_id, room in self.hass.data[DOMAIN]["store"].get_rooms().items():
            if entity_id in get_ac_eids(room.get("devices", [])):
                return str(area_id)
        return None

    async def _async_save_laundry(self) -> None:
        """Persist laundry runs whenever they changed, so they survive a restart."""
        manager = self._dehumidifier_manager
        if manager.laundry_dirty:
            manager.laundry_dirty = False
            laundry = {eid: {**entry, "previous": dict(entry["previous"])} for eid, entry in manager.laundry.items()}
            await self.hass.data[DOMAIN]["store"].async_save_settings({"dehumidifier_laundry": laundry})

    async def async_start_laundry(self, entity_id: str, minutes: float | None = None) -> dict[str, Any]:
        """Start a laundry run on a configured dehumidifier, or extend the running one."""
        manager = self._dehumidifier_manager
        async with manager.lock:
            device = manager.devices.get(entity_id)
            if device is None:
                raise ServiceValidationError(f"{entity_id} is not a dehumidifier configured in RoomMind")
            minutes = minutes or float(device["config"].get("laundry_minutes") or DEFAULT_LAUNDRY_MINUTES)
            until = manager.start_laundry(entity_id, minutes)
        await self._async_save_laundry()
        await self.async_request_refresh()
        return {"entity_id": entity_id, "until": dt_util.utc_from_timestamp(until).isoformat() if until else None}

    async def async_stop_laundry(self, entity_id: str) -> dict[str, Any]:
        """End a laundry run now; the unit goes back to its previous state."""
        async with self._dehumidifier_manager.lock:
            stopped = self._dehumidifier_manager.stop_laundry(entity_id)
        await self._async_save_laundry()
        await self.async_request_refresh()
        return {"entity_id": entity_id, "stopped": stopped}

    async def async_suspend_device(
        self,
        entity_id: str,
        source: str,
        reason: str,
        *,
        min_duration: float,
        expires_in: float,
        urgent: bool,
        allow_fallback: bool,
    ) -> dict[str, Any]:
        """Hold one AC off without touching the room's mode, targets or overrides."""
        area_id = self._ac_area(entity_id)
        if area_id is None:
            raise ServiceValidationError(f"{entity_id} is not an air conditioner configured in RoomMind")
        state = self.hass.states.get(entity_id)
        modes = (state.attributes.get("hvac_modes") or []) if state is not None else []
        if modes and "off" not in modes:
            raise ServiceValidationError(f"{entity_id} has no off mode, so it cannot be suspended")

        # Before anything is awaited: from here on no start can pass the gate. The
        # room lock is not taken, a slow command in the room must not delay the stop.
        created = self._device_holds.suspend(
            entity_id,
            source,
            reason,
            min_duration=min_duration,
            expires_in=expires_in,
            urgent=urgent,
            allow_fallback=allow_fallback,
            heat_source=self._heat_source_states.get(area_id),
            now=time.time(),
        )
        stop = self._hold_stops.setdefault(entity_id, _HoldStop())
        if stop.state != "confirmed" or (state is not None and state.state != "off"):
            self._hold_stops[entity_id] = _HoldStop()  # a new request gets new attempts
        persisted, _ = await asyncio.gather(self._async_save_holds(), self._async_stop_held(entity_id, urgent=urgent))
        self.async_update_listeners()
        await self.async_request_refresh()
        if not persisted:
            raise HomeAssistantError(
                f"{entity_id} is suspended, but this could not be saved and will be lost at a restart"
            )
        return {
            "entity_id": entity_id,
            "status": "created" if created else "renewed",
            "stop_state": self._hold_stops[entity_id].state if entity_id in self._hold_stops else "pending",
            "persisted": True,
            "holds": self.describe_holds(entity_id),
        }

    async def async_resume_device(self, entity_id: str, source: str, reason: str) -> dict[str, Any]:
        """Remove one hold and let the next cycle decide. Never starts the device."""
        self.starts_one_at_a_time()  # Begin the recovery now: no cycle may have seen this hold
        before = self._device_holds.snapshot()
        status = self._device_holds.release(entity_id, source, reason, time.time())
        if status != "not_found" and not await self._async_save_holds():
            await self._async_undo_release(before)
            raise HomeAssistantError(f"The release of {entity_id} could not be saved, so it stays suspended")
        if status == "released" and not is_held(entity_id):
            self._end_interrupted_run(entity_id)
        self.async_update_listeners()
        await self.async_request_refresh()
        pending = [
            hold.min_until
            for hold in self._device_holds.holds(entity_id)
            if (hold.source, hold.reason) == (source, reason) and hold.release_requested
        ]
        return {
            "entity_id": entity_id,
            "status": status,
            "pending_until": dt_util.utc_from_timestamp(pending[0]).isoformat() if pending else None,
            "holds": self.describe_holds(entity_id),
        }

    def _end_interrupted_run(self, entity_id: str) -> None:
        """Forget the run a hold interrupted.

        A release can come before any cycle saw the device off. The room's minimum
        run would then start it again, even at the target.
        """
        area_id = self._ac_area(entity_id)
        if area_id is None:
            return
        room = self.hass.data[DOMAIN]["store"].get_rooms()[area_id]
        for eid in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is not None and state.state not in ("off", "unavailable", "unknown"):
                return  # Still heating or cooling with another device
        self._previous_modes[area_id] = MODE_IDLE
        self._mode_on_since.pop(area_id, None)

    def starts_one_at_a_time(self) -> bool:
        """Whether an AC is held, or was in the last minutes: starts then wait for the meter."""
        if self._device_holds.held_devices():
            self._hold_recovery_until = time.monotonic() + HOLD_RECOVERY_SECONDS
        return time.monotonic() < self._hold_recovery_until

    def describe_holds(self, entity_id: str) -> list[dict[str, Any]]:
        """Holds on a device for responses and entities. Fixed times only, so they are cheap to record."""
        return [
            {
                "source": hold.source,
                "reason": hold.reason,
                "since": dt_util.utc_from_timestamp(hold.created_at).isoformat(),
                "min_until": dt_util.utc_from_timestamp(hold.min_until).isoformat(),
                "expires_at": dt_util.utc_from_timestamp(hold.expires_at).isoformat(),
                "urgent": hold.urgent,
                "allow_fallback": hold.allow_fallback,
                "release_requested": hold.release_requested,
            }
            for hold in self._device_holds.holds(entity_id)
        ]

    def room_hold_status(self, area_id: str) -> dict[str, dict[str, Any]]:
        """Held ACs of a room with their holds and how far the stop got."""
        room = self.hass.data[DOMAIN]["store"].get_rooms().get(area_id) or {}
        return {
            eid: {
                "stop_state": self._hold_stops[eid].state if eid in self._hold_stops else "pending",
                "holds": self.describe_holds(eid),
            }
            for eid in get_ac_eids(room.get("devices", []))
            if is_held(eid)
        }

    async def _async_save_holds(self) -> bool:
        try:
            await self.hass.data[DOMAIN]["store"].async_save_settings({"device_holds": self._device_holds.dump()})
        except Exception:
            _LOGGER.exception("Saving the device holds failed")
            return False
        return True

    async def _async_undo_release(self, before: dict) -> None:
        """Keep devices on hold when their release could not be saved."""
        self._device_holds.restore(before)
        # The store already took over the released state in memory: give it the restored one.
        await self._async_save_holds()

    async def _async_expire_holds(self) -> None:
        """End due holds after a full cycle, so the next one evaluates the device from scratch."""
        if self._in_startup_grace_period():
            return  # States are still arriving after a restart
        before = self._device_holds.snapshot()
        rooms = self.hass.data[DOMAIN]["store"].get_rooms()
        known = {eid for room in rooms.values() for eid in get_ac_eids(room.get("devices", []))}
        changed = self._device_holds.expire(time.time())
        changed = self._device_holds.prune(known) or changed
        if changed and not await self._async_save_holds():
            await self._async_undo_release(before)

    async def _async_enforce_holds(self) -> None:
        """Turn off held devices that run, whether or not RoomMind controls their room."""
        held = self._device_holds.held_devices()
        for eid in set(self._hold_stops) - held:
            del self._hold_stops[eid]
        for eid in sorted(held):
            room_state = self.rooms.get(self._ac_area(eid) or "", {})
            await self._async_stop_held(
                eid,
                # The compressor's minimum run never outranks an open window or a forced off.
                urgent=any(hold.urgent for hold in self._device_holds.holds(eid))
                or bool(room_state.get("window_open") or room_state.get("force_off")),
            )

    async def _async_stop_held(self, entity_id: str, *, urgent: bool) -> None:
        """Turn one held device off, with a time limit and a few spaced attempts."""
        stop = self._hold_stops.setdefault(entity_id, _HoldStop())
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            stop.state = "pending"
            return
        if state.state != "off":
            if not urgent and self._compressor_manager.check_must_stay_active(entity_id):
                stop.state = "waiting_min_run"
                return
            now = time.monotonic()
            if stop.last_attempt is not None and now - stop.last_attempt < HOLD_STOP_RETRY_SECONDS:
                return
            if stop.attempts >= HOLD_STOP_MAX_ATTEMPTS:
                # Somebody or something keeps it on. Report it instead of fighting forever.
                stop.state = "stop_failed"
                return
            stop.state = "pending"
            stop.attempts += 1
            stop.last_attempt = now
            try:
                async with asyncio.timeout(HOLD_STOP_TIMEOUT_SECONDS):
                    await async_turn_off_climate(self.hass, entity_id, area_id="device_hold")
            except TimeoutError:
                _LOGGER.warning("Turning off held device '%s' timed out", entity_id)
            state = self.hass.states.get(entity_id)
        if state is not None and state.state == "off":
            stop.state = "confirmed"
            self._stop_member(entity_id)

    async def _async_process_room(
        self,
        room: dict,
        settings: dict,
        outdoor_forecast: list[dict],
        *,
        command_generation: int | None = None,
    ) -> dict:
        """Process one room while serializing its physical climate commands."""
        area_id = room.get("area_id", "unknown")
        if command_generation is None:
            command_generation = self._manual_command_generations.get(area_id, 0)
        lock = self._room_command_locks.setdefault(area_id, asyncio.Lock())
        # Before the room: its comfort score counts stale air
        air = self._evaluate_air_quality(area_id, room) if has_air_quality_sensor(room) else _NO_AIR_QUALITY
        async with lock:
            room_state = await self._async_process_room_locked(
                room,
                settings,
                outdoor_forecast,
                command_generation=command_generation,
                air_bad_reason=air["air_quality_reason"],
            )
        room_state.update(air)
        return room_state

    async def _async_process_room_locked(
        self,
        room: dict,
        settings: dict,
        outdoor_forecast: list[dict],
        *,
        command_generation: int,
        air_bad_reason: str | None = None,
    ) -> dict:
        """Process a single room: read sensor, evaluate schedule, apply control."""
        area_id = room.get("area_id", "unknown")
        self._model_inputs.begin_cycle(area_id)

        sensor_snapshot = self._humidity_sensor_snapshot.get(area_id)
        current_temp, current_temp_raw, current_humidity, has_external_sensor = (
            sensor_snapshot if sensor_snapshot is not None else self._read_room_sensors(room, area_id)
        )

        # --- Outdoor room: skip all control logic ---
        if room.get("is_outdoor", False):
            self._vacation_mold.pop(area_id, None)
            await self._async_release_valves(area_id, room.get("devices", []))
            return {
                "area_id": area_id,
                "current_temp": current_temp,
                "current_temp_raw": current_temp_raw,
                "current_humidity": current_humidity,
                "target_temp": None,
                "heat_target": None,
                "cool_target": None,
                "schedule_temp_warnings": [],
                "mode": MODE_IDLE,
                "heating_power": 0,
                "device_setpoint": None,
                "window_open": False,
                "override_active": False,
                "override_type": None,
                "override_heat": None,
                "override_cool": None,
                "override_until": None,
                "override_suppressed": False,
                "active_schedule_index": -1,
                "confidence": None,
                "mpc_active": False,
                "presence_away": False,
                "force_off": False,
                "mold_risk_level": "ok",
                "mold_surface_rh": None,
                "mold_prevention_active": False,
                "mold_prevention_reason": None,
                "humidity_problem": None,
                "shading_factor": 1.0,
                "n_observations": 0,
                "blind_position": None,
                "cover_auto_paused": False,
                "cover_forced_reason": "",
                "active_cover_schedule_index": -1,
                "q_occupancy": 0.0,
                "active_heat_sources": None,
                "compressor_protection_active": False,
                "compressor_protection_reason": None,
            }

        # --- Mold risk calculation ---
        (
            mold_risk_level,
            mold_surface_rh,
            mold_prevention_active_room,
            mold_prevention_strategy,
            _,
            mold_estimate_reliable,
            mold_prevention_reason,
        ) = (
            self._humidity_mold_snapshot[area_id]
            if area_id in self._humidity_mold_snapshot
            else await self._evaluate_mold_risk(area_id, current_temp, current_humidity, settings, room)
        )

        # Load schedule blocks once — used for both target temp resolution and MPC lookahead.
        from .utils.schedule_utils import (
            find_rejected_block_temps,
            get_active_schedule_entity,
            make_target_resolver,
            read_schedule_blocks,
        )

        schedule_entity_id = get_active_schedule_entity(self.hass, room)
        schedule_blocks = (
            await read_schedule_blocks(self.hass, schedule_entity_id, cache=self._schedule_blocks_cache)
            if schedule_entity_id
            else None
        )
        schedule_state = self.hass.states.get(schedule_entity_id) if schedule_entity_id else None
        fan_only_schedule_active = bool(schedule_state and schedule_state.state == SCHEDULE_STATE_ON)

        # Scan the whole week so the panel can flag a typo in a block that is not
        # running right now (#395). Only the active schedule is loaded.
        schedule_temp_warnings = find_rejected_block_temps(schedule_blocks, partial(ha_temp_to_celsius, self.hass))

        # Determine dual heat/cool target temperatures
        # Returns TargetTemps(heat, cool). None values mean "force off".
        targets, target_reason = self._resolve_target_temps_and_reason(
            room, settings, schedule_blocks, schedule_entity_id
        )

        # Manual HEAT/COOL selected on the canonical climate pin the room to the
        # logical target of that direction.  AUTO (stored as None) is RoomMind's
        # own control and must keep following override > vacation > presence >
        # schedule > comfort/eco; legacy "auto"/"heat_cool" values mean the same.
        requested_hvac_mode = room.get("room_hvac_mode")
        if requested_hvac_mode in ("auto", "heat_cool"):
            requested_hvac_mode = None
        if requested_hvac_mode in ("heat", "cool"):
            logical_heat = room.get("logical_heat_target", room.get("comfort_heat", DEFAULT_COMFORT_HEAT))
            logical_cool = room.get("logical_cool_target", room.get("comfort_cool", DEFAULT_COMFORT_COOL))
            targets = TargetTemps(
                heat=float(logical_heat) if requested_hvac_mode == "heat" else None,
                cool=float(logical_cool) if requested_hvac_mode == "cool" else None,
            )
            # The room's own manual target, not what the resolution named
            target_reason = ""

        # Against mold in an empty house: a higher target, reached by the ordinary control
        self._track_vacation_mold(
            area_id,
            settings,
            mold_surface_rh
            if target_reason == TARGET_REASON_VACATION
            and mold_estimate_reliable
            and self.outdoor_temp_effective is not None  # the estimate itself lives on with the last reading
            and room.get("climate_mode") != CLIMATE_MODE_COOL_ONLY
            else None,
        )
        vacation_boost = self.vacation_mold_boost(area_id, settings)
        if vacation_boost:
            targets = vacation_targets(room, settings, vacation_boost) or targets

        # Mold prevention is an automatic safety policy. While RoomMind automatic
        # control is enabled it temporarily supersedes OFF/FAN_ONLY/DRY, but the
        # persisted room_hvac_mode is never overwritten. When risk clears the next
        # tick therefore restores exactly the user's previous mode.
        automation_enabled = bool(
            settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)
        )
        mold_prevention_effective = bool(
            mold_prevention_active_room
            and automation_enabled
            and mold_prevention_strategy
            and mold_prevention_strategy != "dehumidifier"
        )
        previous_mold_strategy = self._mold_active_strategies.get(area_id)
        pending_restore = self._mold_restore_modes.get(area_id)
        # A new explicit user mode selection always wins over a stale pending
        # restore left by an earlier mold-prevention takeover.
        if pending_restore is not None and pending_restore != requested_hvac_mode:
            self._mold_restore_modes.pop(area_id, None)
            pending_restore = None

        if mold_prevention_effective and mold_prevention_strategy is not None:
            self._mold_active_strategies[area_id] = mold_prevention_strategy
            self._mold_restore_modes.pop(area_id, None)
            pending_restore = None
        elif previous_mold_strategy is not None:
            self._mold_active_strategies.pop(area_id, None)
            # When prevention itself woke an otherwise-off AC, its *physical*
            # pre-cycle state must win over a saved, preservation-only DRY mode.
            # A mode selected after the takeover still wins as a manual request.
            auto_owned_same_request = any(
                room_mode == requested_hvac_mode
                for _, room_mode in self._mold_dry_original_modes.get(area_id, {}).values()
            )
            if requested_hvac_mode in ("fan_only", "dry") and not auto_owned_same_request:
                self._mold_restore_modes[area_id] = requested_hvac_mode
                pending_restore = requested_hvac_mode

        mold_restore_mode = pending_restore
        effective_requested_hvac_mode = requested_hvac_mode
        if mold_prevention_effective:
            # Prevention is DRY only: no thermal setpoint, AC auxiliary routing owns actuation.
            effective_requested_hvac_mode = mold_prevention_strategy
            force_off = False
            targets = TargetTemps(heat=None, cool=None)
        else:
            manual_aux_or_off = requested_hvac_mode in ("off", "dry", "fan_only")
            force_off = targets.heat is None and targets.cool is None or manual_aux_or_off
            night_targets, night_progress = apply_night_targets(room, targets, dt_util.now())
            if target_reason != TARGET_REASON_PETS:  # these have their own night rule; the fan stays quiet
                targets = night_targets
        if mold_prevention_effective:
            night_progress = 0.0
        assigned_dehumidifier = self._dehumidifier_manager.assignments.get(area_id)
        dedicated_mold_active = bool(
            mold_prevention_active_room
            and automation_enabled
            and mold_prevention_strategy == "dehumidifier"
            and assigned_dehumidifier
            and self._dehumidifier_manager.devices[assigned_dehumidifier]["commanded"] is True
        )
        mold_prevention_active_room = mold_prevention_effective or dedicated_mold_active
        presence_away = not room.get("ignore_presence", False) and self._is_presence_away(room, settings)
        pet_plan = self.occupancy.pet_plan(room, settings)

        def future_targets(away: bool) -> Callable[[float], TargetTemps]:
            base = make_target_resolver(
                schedule_blocks,
                room,
                settings,
                hass=self.hass,
                presence_away=away,
                pets=pet_plan,
                vacation_boost=vacation_boost,
            )
            return self._lookahead_resolver(base, room, settings, away, pet_plan)

        target_resolver: Callable[[float], TargetTemps] | None = None
        if room.get("preconditioning_enabled", True):
            target_resolver = self.occupancy.with_expected_return(settings, presence_away, future_targets)

        # --- Compute residual heat from previous cycle state ---
        system_type = room.get("heating_system_type", "")
        q_residual = self._residual_tracker.get_q_residual(
            area_id,
            system_type,
            self._previous_modes.get(area_id, MODE_IDLE),
        )
        # Learned afterglow in control (room switch, off by default): the controller gets the
        # learned scale / decay, the run in progress and a lag-corrected start; the EKF keeps
        # the profile's q_residual (the scale is learned against the EKF's own idle drift).
        afterglow, q_residual_control = self._afterglow_inputs(
            area_id, room, system_type, has_external_sensor, current_temp, q_residual
        )

        # Read current cover positions for shading factor
        cover_eids: list[str] = room.get("covers", [])
        cover_pos_result = self._cover_orchestrator.read_positions(area_id, room)
        shading_factor = cover_pos_result.shading_factor

        # Read occupancy sensors for thermal model (OR logic: any sensor "on" → occupied)
        q_occupancy = 0.0
        for occ_eid in room.get("occupancy_sensors", []):
            occ_state = self.hass.states.get(occ_eid)
            if occ_state and occ_state.state == "on":
                q_occupancy = 1.0
                break
            # unavailable/unknown/off → skip (conservative: no occupancy heat)

        # Adaptive Thermal Comfort: the same object raises the live target and the look-ahead.
        # base_targets stay what the user's settings ask for.
        base_targets = targets
        comfort = self.adaptive_comfort.room(
            area_id,
            room,
            settings,
            shading=shading_factor,
            outdoor=self.outdoor_temp_effective,
            target_reason=target_reason,
            presence_away=presence_away,
            # shortcut: the window state of the last cycle, so the panel shows a newly opened window
            # one cycle (30 s) late; control idles on it anyway. Move after the window update if it matters.
            window_paused=self._window_manager.is_paused(area_id),
            mold_prevention=mold_prevention_effective,
            in_comfort_block=self._comfort_block_at(schedule_entity_id, schedule_blocks, schedule_state),
        )
        if comfort is None:
            self.room_comfort.pop(area_id, None)
        else:
            self.room_comfort[area_id] = comfort
            targets = comfort.apply(base_targets, time.time())
            # Without pre-conditioning the planner looks at no future target, so the offset of now holds
            if target_resolver is not None:
                target_resolver = comfort.wrap(target_resolver)

        # Determine and apply mode with MPC controller
        control_room = room
        if mold_prevention_effective and effective_requested_hvac_mode != requested_hvac_mode:
            control_room = dict(room)
            control_room["room_hvac_mode"] = effective_requested_hvac_mode
        # The season gate yields to a cold room, not to a comfort estimate
        gate_rescue = self._outdoor_gate_rescue(area_id, current_temp, base_targets)
        if gate_rescue:
            # Transient, never persisted: a copy, not the stored room dict.
            control_room = dict(control_room)
            control_room["_outdoor_gate_rescue"] = gate_rescue
        vacation_no_cooling = (
            target_reason == TARGET_REASON_VACATION
            and not force_off
            and base_targets.heat is not None  # None while mold prevention dries: it keeps the AC
            and base_targets.cool is None
        )
        if vacation_no_cooling and room.get("climate_mode") != CLIMATE_MODE_COOL_ONLY:
            # An AC that regulates itself would otherwise cool down to the heating target
            control_room = {**control_room, "climate_mode": CLIMATE_MODE_HEAT_ONLY}

        # The controller plans with the rate of the sources that heat the room now (P1)
        self._model_manager.set_source_hint(area_id, self._source_hint(room, area_id))
        controller = MPCController(
            self.hass,
            control_room,
            model_manager=self._model_manager,
            outdoor_temp=self.outdoor_temp_effective,
            outdoor_forecast=outdoor_forecast,
            settings=settings,
            previous_mode=self._previous_modes.get(area_id, MODE_IDLE),
            mode_on_since=self._mode_on_since.get(area_id),
            has_external_sensor=has_external_sensor,
            target_resolver=target_resolver,
            q_solar=self._current_q_solar,
            latitude=self.hass.config.latitude,
            longitude=self.hass.config.longitude,
            cloud_series=WeatherManager.extract_cloud_series(outdoor_forecast),
            q_residual=q_residual_control,
            heating_system_type=system_type,
            shading_factor=shading_factor,
            q_occupancy=q_occupancy,
            head_offsets=self._head_offsets.offset if settings.get("ac_head_offset_enabled", False) else None,
            afterglow=afterglow,
        )
        mode, power_fraction = await controller.async_evaluate(current_temp, targets)
        if vacation_no_cooling and mode == MODE_COOLING:
            mode, power_fraction = MODE_IDLE, 0.0
        # The sensor-lag correction follows the final mode (see _observe_and_train), not this decision
        afterglow_plan = controller.last_plan if afterglow is not None else None

        # Compute effective single target_temp for display/history (mode + climate_mode aware)
        climate_mode = room.get("climate_mode", "auto")
        if climate_mode == CLIMATE_MODE_COOL_ONLY:
            target_temp = targets.cool
        elif climate_mode == CLIMATE_MODE_HEAT_ONLY:
            target_temp = targets.heat
        else:  # auto
            if mode == MODE_HEATING and targets.heat is not None:
                target_temp = targets.heat
            elif mode == MODE_COOLING and targets.cool is not None:
                target_temp = targets.cool
            else:
                target_temp = targets.heat if targets.heat is not None else targets.cool

        # Force idle when target resolved to "off" (presence away or schedule off)
        if force_off:
            mode = MODE_IDLE
            power_fraction = 0.0

        # Store MPC prediction forecast for analytics
        if controller.last_plan and len(controller.last_plan.temperatures) > 1:
            plan = controller.last_plan
            now_ts = time.time()
            dt_s = plan.dt_minutes * 60
            self._prediction_forecasts[area_id] = [
                {"ts": round(now_ts + i * dt_s, 1), "temp": round(t, 2)} for i, t in enumerate(plan.temperatures)
            ]
        else:
            self._prediction_forecasts.pop(area_id, None)

        # Pause climate control when any window/door is open (with configurable delays)
        window_states = self._read_window_states(room)
        # A sensor without a state waits out the grace period like an unavailable one:
        # a missing registry entry does not prove deletion (YAML entities have none).
        private_sensors, public_sensors = self._window_privacy(room)
        raw_state = self._window_manager.resolve_raw(
            area_id, window_states, private=private_sensors, public=public_sensors
        )
        # Pending: sensors unavailable and no state known yet (typically right after
        # a restart). Keep the current pause state and send no commands; update()
        # is skipped so the first real reading still counts as the first observation (#437).
        window_pending = raw_state is None
        if raw_state is None:
            raw_open = True  # skips EKF training like an open_delay window
            window_open = self._window_manager.is_paused(area_id)
        else:
            raw_open = raw_state
            window_open = self._window_manager.update(
                area_id,
                raw_state,
                room.get("window_open_delay", 0),
                room.get("window_close_delay", 0),
                room.get("window_recovery_ramp_minutes", 15) if room.get("window_smart_recovery_enabled", False) else 0,
            )
        if window_open or window_pending:
            mode = MODE_IDLE
            power_fraction = 0.0
        window_recovery_progress = self._window_manager.recovery_progress(area_id)
        if not window_open and window_recovery_progress < 1:
            power_fraction *= window_recovery_progress
        window_impact_c: float | None = None
        window_open_minutes: int | None = None
        window_recovery_minutes: int | None = None
        baseline = self._window_impact_manager.update(area_id, window_open, current_temp)
        if baseline is not None:
            window_open_minutes = int((time.time() - baseline.started_at) / 60)
            if self.outdoor_temp_effective is not None:
                try:
                    expected = self._model_manager.get_model(area_id).predict(
                        baseline.temp,
                        self.outdoor_temp_effective,
                        0.0,
                        max(0.0, (time.time() - baseline.started_at) / 60),
                    )
                    window_impact_c = round(current_temp - expected, 2) if current_temp is not None else None
                except Exception:
                    pass
            window_recovery_minutes = self._estimate_window_recovery_minutes(area_id, current_temp, targets, mode)
        await self._notify_window_open(area_id, window_open, window_open_minutes, window_impact_c, settings)

        apply_control = command_generation == self._manual_command_generations.get(area_id, 0)
        climate_active = (
            apply_control and settings.get("climate_control_active", True) and room.get("climate_control_enabled", True)
        )
        # Startup guard: Full Control room without any temperature reading yet —
        # leave devices in their current state instead of idling them.
        waiting_for_temp = has_external_sensor and self._waiting_for_first_reading(area_id)
        waiting_for_data = waiting_for_temp or window_pending
        if (
            climate_active
            and has_external_sensor
            and not waiting_for_temp
            and area_id not in self._had_valid_temp
            and area_id not in self._startup_guard_warned
        ):
            self._startup_guard_warned.add(area_id)
            _LOGGER.warning(
                "Room '%s': no temperature reading within %ds after startup, "
                "resuming control (devices stay off until the sensor reports)",
                area_id,
                MAX_SENSOR_STALENESS,
            )

        # Read device temperature limits for dynamic boost targets
        trv_max_temps: list[float] = []
        for eid in get_trv_eids(room.get("devices", [])):
            st = self.hass.states.get(eid)
            if st and st.attributes.get("max_temp") is not None:
                trv_max_temps.append(ha_temp_to_celsius(self.hass, st.attributes["max_temp"]))
        device_max_temp = min(trv_max_temps) if trv_max_temps else None

        ac_min_temps: list[float] = []
        ac_max_temps: list[float] = []
        for eid in get_ac_eids(room.get("devices", [])):
            st = self.hass.states.get(eid)
            if st:
                if st.attributes.get("min_temp") is not None:
                    ac_min_temps.append(ha_temp_to_celsius(self.hass, st.attributes["min_temp"]))
                if st.attributes.get("max_temp") is not None:
                    ac_max_temps.append(ha_temp_to_celsius(self.hass, st.attributes["max_temp"]))
        device_min_temp = max(ac_min_temps) if ac_min_temps else None
        ac_device_max_temp = min(ac_max_temps) if ac_max_temps else None

        # Exclude TRVs currently being valve-protection-cycled from normal control
        cycling_eids = {
            eid for eid in get_trv_eids(room.get("devices", [])) if self._valve_manager.is_entity_cycling(eid)
        }

        # External holds: the demand stays as computed here, only its delivery changes
        held_acs = {eid for eid in get_ac_eids(room.get("devices", [])) if is_held(eid)}
        requested_mode, requested_power = mode, power_fraction
        fixed_source = self._device_holds.fixed_heat_source(held_acs)
        # A person's choice of source for the house or this room (a hold comes first)
        choice = effective_choice(settings, room, time.time())
        self._heat_source_choices[area_id] = choice
        chosen_source = None
        if choice != "auto" and fixed_source is None:
            native = room.get("native_heat_source", False)
            chosen_source = {
                "radiators": "boiler" if native else "primary",
                "ac": "heat_pump" if native else "secondary",
                "both": "hybrid" if native else "both",
            }[choice]
        if choice == "ac" and mode == MODE_HEATING and not get_ac_eids(room.get("devices", [])):
            mode, power_fraction = MODE_IDLE, 0.0  # radiators only: nothing may heat
        # The room's lasting strategy: only without a manual choice or a binding hold
        strategy = strategy_policy(room) if choice == "auto" and fixed_source is None else STRATEGY_AUTO
        self._heat_source_strategies[area_id] = strategy.strategy
        if self._strategy_fallback.get(area_id) != strategy.strategy:
            self._strategy_fallback.pop(area_id, None)
        if self._strategy_unusable_since.get(area_id, (strategy.strategy,))[0] != strategy.strategy:
            self._strategy_unusable_since.pop(area_id, None)
        self._track_preferred_outage(area_id, room, strategy, held_acs)
        # The outdoor temperature lets the room's AC heat (only a strategy acts on it)
        ac_allowed = not strategy.active or (
            self.outdoor_temp_effective is None
            or self.outdoor_temp_effective
            >= float(room.get("heat_source_ac_min_outdoor", DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR))
        )
        # Every hold allows another source and no other AC is left: the radiators take over
        hold_fallback = (
            bool(held_acs)
            and fixed_source is None
            and held_acs >= set(get_ac_eids(room.get("devices", [])))
            and (strategy.preferred != "ac" or strategy.allows("unavailable"))
            # Under a strategy the fallback needs a radiator that answers, or it is no fallback
            and (
                not strategy.active
                or any(
                    (shown := self.hass.states.get(eid)) is not None and shown.state not in ("unavailable", "unknown")
                    for eid in get_trv_eids(room.get("devices", []))
                )
            )
        )
        if hold_fallback and strategy.preferred == "ac" and mode == MODE_HEATING:
            self._strategy_fallback[area_id] = strategy.strategy  # its return waits for the boiler run

        # Heat source orchestration: legacy routing plus native hybrid mode.
        heat_source_plan = None
        native_budget_checked = False  # True once native routing made the budget request
        if (
            room.get("heat_source_orchestration", False)
            and not hold_fallback
            and mode == MODE_HEATING
            and has_external_sensor
            and (
                room.get("native_heat_source", False)
                or (get_trv_eids(room.get("devices", [])) and get_ac_eids(room.get("devices", [])))
            )
        ):
            previous_source = self._heat_source_states.get(area_id, "inactive")
            if area_id in self._power_wait_fallback and previous_source == "both":
                # The radiators only stayed for the handover: routing starts from them, not from "both"
                previous_source = "primary"
            # A pre-heat runs towards the coming block's target, not the eco target still in force
            source_target = controller.direct_target(mode, targets.heat) if targets.heat is not None else None
            if room.get("native_heat_source", False):
                heat_pump_denied = False
                heat_source_plan = evaluate_native_heat_sources(
                    room,
                    mode,
                    power_fraction,
                    current_temp,
                    source_target,
                    self.outdoor_temp_effective,
                    previous_source,
                    self.hass,
                )
                if (
                    fixed_source is None
                    and heat_source_plan
                    and heat_source_plan.active_sources in ("heat_pump", "hybrid")
                ):
                    native_budget_checked = True
                    # Routing history is not proof of physical operation: an
                    # external off command may have stopped the AC meanwhile.
                    running = any(
                        is_compressor_active(self.hass.states.get(eid)) for eid in get_ac_eids(room.get("devices", []))
                    )
                    if not self._power_budget_manager.request_heat_pump(
                        area_id,
                        self._ac_start_budget_w(area_id, "heating", float(room.get("heat_pump_power_watts", 0) or 0)),
                        running,
                    ):
                        heat_pump_denied = True
                        heat_source_plan = evaluate_native_heat_sources(
                            room,
                            mode,
                            power_fraction,
                            current_temp,
                            source_target,
                            self.outdoor_temp_effective,
                            previous_source,
                            self.hass,
                            allow_heat_pump=False,
                        )
                # Source dwell complements compressor protection and avoids
                # heat-pump/hybrid/boiler flapping on noisy sensor readings.
                # Never dwell on a source whose devices are no longer usable.
                usable_types = {c.device_type for c in heat_source_plan.commands} if heat_source_plan else set()
                previous_usable = (previous_source not in ("heat_pump", "hybrid") or "ac" in usable_types) and (
                    previous_source not in ("boiler", "hybrid") or "thermostat" in usable_types
                )
                if (
                    fixed_source is None
                    and heat_source_plan
                    and previous_source not in ("inactive", "none")
                    and heat_source_plan.active_sources != previous_source
                    and not heat_pump_denied
                    and previous_usable
                ):
                    dwell = float(room.get("heat_source_min_dwell_minutes", DEFAULT_HEAT_SOURCE_MIN_DWELL_MINUTES)) * 60
                    within_dwell = time.monotonic() - self._heat_source_changed_at.get(area_id, 0) < dwell
                    if within_dwell and previous_source in ("heat_pump", "hybrid") and not native_budget_checked:
                        # The dwell would (re)start the AC: admit it against the
                        # shared budget first, or let the new plan stand.
                        native_budget_checked = True
                        within_dwell = self._power_budget_manager.request_heat_pump(
                            area_id,
                            self._ac_start_budget_w(
                                area_id, "heating", float(room.get("heat_pump_power_watts", 0) or 0)
                            ),
                            any(
                                is_compressor_active(self.hass.states.get(eid))
                                for eid in get_ac_eids(room.get("devices", []))
                            ),
                        )
                    if within_dwell:
                        for command in heat_source_plan.commands:
                            command.active = (
                                command.device_type == "ac" and previous_source in ("heat_pump", "hybrid")
                            ) or (command.device_type == "thermostat" and previous_source in ("boiler", "hybrid"))
                            command.power_fraction = power_fraction if command.active else 0.0
                            command.reason = "minimum_dwell"
                        heat_source_plan.active_sources = previous_source
                        heat_source_plan.reason = "minimum_dwell"
            else:
                band = float(settings.get("heat_source_outdoor_hysteresis", HEAT_SOURCE_HYSTERESIS))
                min_switch = 60 * float(
                    settings.get("heat_source_min_switch_minutes", DEFAULT_HEAT_SOURCE_MIN_SWITCH_MINUTES)
                )
                last_source, switched_at = self._last_heat_source.get(area_id, (None, -math.inf))
                heat_source_plan = evaluate_heat_sources(
                    room_config=room,
                    mode=mode,
                    power_fraction=power_fraction,
                    current_temp=current_temp,
                    # A pre-heat works towards the upcoming target: pick the sources for that one
                    target_temp=source_target,
                    outdoor_temp=self.outdoor_temp_effective,
                    previous_active_sources=previous_source,
                    hass=self.hass,
                    outdoor_hysteresis=band,
                    # With the default settings a new run starts without a memory, as before
                    outdoor_source=last_source if band > HEAT_SOURCE_HYSTERESIS or min_switch > 0 else None,
                    keep_source=last_source if time.monotonic() - switched_at < min_switch else None,
                )
                if strategy.active:
                    heat_source_plan = self._route_by_strategy(
                        area_id,
                        room,
                        settings,
                        strategy,
                        heat_source_plan,
                        held_acs,
                        power_fraction,
                        ac_allowed,
                        targets.heat,
                    )
                elif (
                    heat_source_plan is not None
                    and fixed_source is None
                    and chosen_source is None
                    and heat_source_plan.active_sources in ("primary", "secondary")
                    and heat_source_plan.active_sources != last_source
                    and area_id not in self._power_wait_fallback  # It records its own switches
                ):
                    # The first choice is no switch, so it does not start the minimum time
                    self._last_heat_source[area_id] = (
                        heat_source_plan.active_sources,
                        -math.inf if last_source is None else time.monotonic(),
                    )
            if heat_source_plan is not None and fixed_source is not None:
                _keep_heat_source(heat_source_plan, fixed_source, power_fraction)
            elif heat_source_plan is not None and chosen_source is not None:
                _keep_heat_source(heat_source_plan, chosen_source, power_fraction, "manual_choice")
            if heat_source_plan is not None:
                if heat_source_plan.active_sources != previous_source:
                    self._heat_source_changed_at[area_id] = time.monotonic()
                self._heat_source_states[area_id] = heat_source_plan.active_sources
            else:
                # Orchestrator returned None (e.g. missing current/target temp).
                # The non-orchestrated async_apply path commands all devices,
                # so clear stale state to prevent the master-demand filter
                # from acting on a previous orchestration decision.
                self._heat_source_states.pop(area_id, None)
        else:
            # Orchestration not active for this room — remove stale state
            # so re-enabling starts fresh.
            self._heat_source_states.pop(area_id, None)

        if strategy.active and mode == MODE_HEATING and heat_source_plan is not None:
            if heat_source_plan.active_sources == "none":
                # The strategy lets nothing heat now: the room is idle, it asks the boiler for nothing
                mode, power_fraction = MODE_IDLE, 0.0

        # Radiators heating while the AC waited for power hold until the AC really runs
        power_wait_hold = self._apply_power_wait_fallback(
            area_id, settings, mode, choice, heat_source_plan, power_fraction, held_acs, strategy
        )

        self._boiler_standin_acs.pop(area_id, None)
        # Radiators are the chosen source but the boiler is not running (start
        # quorum not reached, min-off, fault).  Rather than leaving the room
        # cold, heat with the room's AC meanwhile.  active_sources is left as
        # is so the room keeps counting towards the boiler quorum; once the
        # boiler runs, the next plan routes heat back to the radiators.
        if (
            heat_source_plan is not None
            and mode == MODE_HEATING
            and settings.get("boiler_entity")
            and not self._boiler_manager.heat_available
            and choice != "radiators"  # the person asked for the boiler, not for a stand-in
            and not power_wait_hold  # the AC still waits for power
            and not any(c.device_type == "ac" and c.active for c in heat_source_plan.commands)
            and (
                # A strategy's AC stands in only for a real boiler outage, and only for radiators it routed
                not strategy.active
                or (
                    strategy.preferred == "thermostat"
                    and strategy.allows("unavailable")
                    and ac_allowed
                    and self._boiler_manager.state == BoilerState.FAULT
                    and any(c.device_type == "thermostat" and c.active for c in heat_source_plan.commands)
                )
            )
        ):
            for command in heat_source_plan.commands:
                if command.device_type == "ac" and command.entity_id not in held_acs:
                    command.active = True
                    command.power_fraction = power_fraction
                    command.reason = "boiler_waiting"
            if any(c.device_type == "ac" and c.active for c in heat_source_plan.commands):
                heat_source_plan.reason = "boiler_waiting_ac_fallback"

        # Before the power budget: an AC that waits for the margin must not reserve power
        margin_acs: set[str] = set()
        if mode == MODE_HEATING and current_temp is not None and targets.heat is not None:
            margin_acs = self._acs_below_start_margin(
                area_id, room, controller.direct_target(mode, targets.heat) - current_temp
            )
            if heat_source_plan is not None:
                margin_acs &= {command.entity_id for command in heat_source_plan.commands if command.active}

        waiting_acs = held_acs | margin_acs
        if waiting_acs and mode != MODE_IDLE:
            if mode == MODE_COOLING:
                deliverable = set(get_ac_eids(room.get("devices", [])))
            elif heat_source_plan is not None:
                deliverable = {command.entity_id for command in heat_source_plan.commands if command.active}
            elif fixed_source is not None and room.get("heat_source_orchestration", False):
                # No routing result: the plain path would heat with every device, radiators included
                deliverable = set()
            else:
                deliverable = set(get_all_entity_ids(room.get("devices", [])))
            if not deliverable - waiting_acs:
                # An idle room never asks for the boiler
                mode = MODE_IDLE
                power_fraction = 0.0

        # Shared electrical budget.  Native heat-source routing has already
        # made this request above; every other AC start is admitted here in the
        # stable, priority-sorted room order of this update cycle.
        budget_blocked_acs: set[str] = set()
        ac_eids = set(get_ac_eids(room.get("devices", []))) - waiting_acs
        if strategy.active and heat_source_plan is not None and mode == MODE_HEATING:
            # Only the heads the strategy routed ask for power or count as already running
            ac_eids &= {c.entity_id for c in heat_source_plan.commands if c.device_type == "ac" and c.active}
        native_budget_checked = bool(
            native_budget_checked
            and heat_source_plan is not None
            and heat_source_plan.reason != "boiler_waiting_ac_fallback"
        )
        plan_uses_ac = heat_source_plan is None or any(
            command.device_type == "ac" and command.active and command.entity_id not in waiting_acs
            for command in heat_source_plan.commands
        )
        # The group decides first: a head it holds back asks for no power and reports its group reason
        group_lets_start = any(
            is_compressor_active(self.hass.states.get(eid))
            or self._compressor_manager.activation_block_reason(eid) is None
            for eid in ac_eids
        )
        if (
            ac_eids
            and mode in (MODE_HEATING, MODE_COOLING)
            and plan_uses_ac
            and not native_budget_checked
            and group_lets_start
        ):
            nominal_w = float(room.get("heat_pump_power_watts", 0) or 0)
            already_running = any(is_compressor_active(self.hass.states.get(entity_id)) for entity_id in ac_eids)
            if not self._power_budget_manager.request_heat_pump(
                area_id,
                self._ac_start_budget_w(
                    area_id,
                    "heating" if mode == MODE_HEATING else "cooling",
                    nominal_w,
                ),
                already_running,
            ):
                budget_blocked_acs = ac_eids
                # Cooling has no non-AC fallback. Heating may still be
                # served by TRVs, so only exclude the AC commands there.
                if mode == MODE_COOLING or not get_trv_eids(room.get("devices", [])):
                    mode = MODE_IDLE
                    power_fraction = 0.0
                elif (
                    heat_source_plan is not None
                    and choice != "ac"
                    and self._strategy_allows_power_wait(strategy)
                    and self._waited_for_power(area_id, settings)
                ):
                    # Waited long enough: the radiators heat until the AC gets power again
                    radiators = [c for c in heat_source_plan.commands if c.device_type == "thermostat"]
                    for command in radiators:
                        command.active, command.power_fraction, command.reason = True, power_fraction, "power_wait"
                    if radiators:
                        heat_source_plan.active_sources = "primary"
                        heat_source_plan.reason = "power_wait"
                        self._heat_source_states[area_id] = "primary"
                        if area_id not in self._power_wait_fallback:
                            self._power_wait_fallback[area_id] = {
                                "since": time.monotonic(),
                                "choice": choice,
                                "strategy": strategy.strategy,
                                "wait_since": self.rooms.get(area_id, {}).get("power_budget_waiting_since"),
                            }
                            if not strategy.active:  # this history belongs to the automatic routing
                                self._last_heat_source[area_id] = ("primary", time.monotonic())

        if (
            strategy.active
            and mode == MODE_HEATING
            and heat_source_plan is not None
            and not any(
                c.active and c.entity_id not in budget_blocked_acs | held_acs for c in heat_source_plan.commands
            )
        ):
            # Every source the strategy routed is held back (power, suspension): the room waits idle,
            # so no group master or boiler is woken for it. The power wait keeps counting.
            mode, power_fraction = MODE_IDLE, 0.0

        # Compressor group constraints
        all_device_eids = get_all_entity_ids(room.get("devices", []))
        compressor_forced_on: set[str] = set()
        compressor_forced_off: set[str] = set()
        compressor_idled: set[str] = set()  # ACs the group idles the whole room for (the set is cleared below)
        modulating_acs: set[str] = set()
        compressor_protection_reason: str | None = None
        block_reasons: set[str] = set()

        plan_parked_eids = (
            {cmd.entity_id for cmd in heat_source_plan.commands if not cmd.active}
            if heat_source_plan is not None and mode == MODE_HEATING
            else set()
        )
        # Under a strategy only the devices it routed may take a group slot (not a head it left out)
        strategy_routed = (
            {cmd.entity_id for cmd in heat_source_plan.commands if cmd.active}
            if strategy.active and heat_source_plan is not None and mode == MODE_HEATING
            else None
        )

        if all_device_eids and climate_active and not window_open and not force_off:
            for eid in all_device_eids:
                if eid in held_acs or self._compressor_manager.get_group_for_entity(eid) is None:
                    continue
                if mode == MODE_HEATING:
                    self._compressor_manager.end_modulation(eid)
                if mode != MODE_IDLE:
                    block = None if eid in margin_acs else self._compressor_manager.activation_block_reason(eid)
                    if block is not None:
                        block_reasons.add(block)
                    if eid in margin_acs or block is not None:
                        compressor_forced_off.add(eid)
                    else:
                        enforced = self._compressor_manager.get_enforced_action(eid)
                        if enforced is not None and enforced != "idle":
                            if (mode == MODE_HEATING and enforced == "cool") or (
                                mode == MODE_COOLING and enforced == "heat"
                            ):
                                compressor_forced_off.add(eid)
                    # The room still heats, but the heat-source plan parks this
                    # device: for the compressor that is a stop like any other.
                    if eid in plan_parked_eids and self._compressor_manager.check_must_stay_active(eid):
                        compressor_forced_on.add(eid)
                    elif (
                        eid not in compressor_forced_off
                        and eid not in plan_parked_eids
                        and eid not in budget_blocked_acs
                        and (strategy_routed is None or eid in strategy_routed)
                        and not is_compressor_active(self.hass.states.get(eid))
                    ):
                        # Its slot, before the room's next head or a later room is checked
                        self._compressor_manager.claim(eid, area_id)
                else:
                    if self._compressor_manager.check_must_stay_active(eid):
                        compressor_forced_on.add(eid)
                    elif not mold_prevention_effective and self._may_modulate(
                        area_id,
                        room,
                        eid,
                        targets.heat - current_temp if targets.heat is not None and current_temp is not None else None,
                        controller._get_can_heat_cool()[0],
                        requested_hvac_mode,
                    ):
                        modulating_acs.add(eid)
                        compressor_forced_on.add(eid)

            # Exposed for the UI (#compressor-protection-visibility). Must be
            # captured here, before the "fully blocked" branch below clears
            # compressor_forced_off — otherwise a room idled entirely by the
            # shared-compressor guard would silently look like a normal idle.
            if margin_acs and compressor_forced_off <= margin_acs:
                # Also when the room was already set to idle above
                compressor_protection_reason = "start_margin"
            elif compressor_forced_off:
                # Without a minimum off time, the group runs its most heads at once
                compressor_protection_reason = "max_active" if block_reasons == {"max_active"} else "min_off"
            elif compressor_forced_on:
                compressor_protection_reason = "modulating" if compressor_forced_on == modulating_acs else "min_run"

            # In cooling mode only ACs can cool, so TRVs must not prevent the IDLE
            # transition when all cooling-capable devices are blocked.  In heating
            # mode both TRVs and ACs can contribute, so the full device set applies.
            _mode_relevant_eids = (
                set(get_ac_eids(room.get("devices", []))) if mode == MODE_COOLING else set(all_device_eids)
            ) - held_acs
            if compressor_forced_off and _mode_relevant_eids and compressor_forced_off >= _mode_relevant_eids:
                mode = MODE_IDLE
                power_fraction = 0.0
                compressor_idled = set(compressor_forced_off)
                compressor_forced_off.clear()

        # Central boiler gate.  A room may *want* radiator heat (and keeps
        # counting towards the boiler quorum through commanded_mode), but its
        # TRVs stay closed until the boiler is actually starting or running:
        # opening a valve with no hot water wastes battery and teaches the
        # thermal model that the radiator does nothing.  Bypass TRVs are owned
        # by the boiler manager and are never written by room control.
        # So is a support valve it opened, until it is closed again or this room heats with it.
        room_trv_eids = set(get_trv_eids(room.get("devices", [])))
        if climate_active and not waiting_for_data and mode == MODE_HEATING:
            if heat_source_plan is not None:
                heating_trvs = {c.entity_id for c in heat_source_plan.commands if c.active} & room_trv_eids
            else:
                heating_trvs = room_trv_eids if strategy.preferred != "ac" or hold_fallback else set()
            self._boiler_manager.hand_over(settings, heating_trvs)
        boiler_bypass_eids = self._boiler_manager.owned_valves(settings)
        if room_trv_eids & self.support_valves:
            self._support_heat_until[area_id] = time.monotonic() + SUPPORT_HEAT_SECONDS
        radiators_blocked = bool(
            settings.get("boiler_entity")
            and climate_active
            and mode == MODE_HEATING
            and room_trv_eids
            and not self._boiler_manager.heat_available
            # Under a strategy only radiators it routed wait for the boiler (no plan: a suspension's
            # radiator fallback heats through the plain path, so its valves wait as well)
            and (
                not strategy.active
                or heat_source_plan is None
                or any(c.device_type == "thermostat" and c.active for c in heat_source_plan.commands)
            )
        )
        boiler_wait_eids = room_trv_eids - boiler_bypass_eids if radiators_blocked else set()
        # Radiators an AC strategy keeps out are closed outright too, in any mode: on their idle
        # action (setback) or a pinned valve they would still heat from another room's boiler run.
        policy_closed_trvs: set[str] = set()
        # A suspension's radiator fallback keeps its radiators only while it delivers heat
        if strategy.preferred == "ac" and not (hold_fallback and mode == MODE_HEATING):
            routed = (
                {c.entity_id for c in heat_source_plan.commands if c.device_type == "thermostat" and c.active}
                if heat_source_plan is not None
                else set()
            )
            policy_closed_trvs = room_trv_eids - boiler_bypass_eids - routed
        # Too cold for the AC: a head the strategy parked stops even when the room went idle, where
        # its idle action (setback) would keep it heating. Its compressor minimum run still comes first.
        # Likewise a heating head the strategy left out (radiators preferred, or a fallback): an
        # inactive command only reaches the AC's idle action, and setback would keep it heating.
        policy_off_acs: set[str] = set()
        if strategy.active and mode in (MODE_HEATING, MODE_IDLE):
            # Only heads in a heating state: a fan_only or dry head is not this rule's business
            heating_heads = {
                eid
                for eid in get_ac_eids(room.get("devices", []))
                if ac_can_heat(self.hass, eid)
                and (shown := self.hass.states.get(eid)) is not None
                and shown.state in ("heat", "heat_cool", "auto")
            }
            routed_acs = (
                {c.entity_id for c in heat_source_plan.commands if c.device_type == "ac" and c.active}
                if heat_source_plan is not None and mode == MODE_HEATING
                else set()
            )
            # Too cold, radiators preferred (also once idle), or parked while the room heats
            if not ac_allowed or strategy.preferred == "thermostat" or mode == MODE_HEATING:
                # The compressor's minimum run still comes first, an optional modulation does not
                policy_off_acs = (
                    heating_heads - routed_acs - held_acs - budget_blocked_acs - (compressor_forced_on - modulating_acs)
                )
        device_forced_off = compressor_forced_off | boiler_wait_eids
        # The room is only "waiting" when nothing else heats it meanwhile.
        heating_acs = (
            set(get_ac_eids(room.get("devices", []))) - budget_blocked_acs - device_forced_off - held_acs
            if mode == MODE_HEATING and check_acs_can_heat(self.hass, room)
            else set()
        )
        if heating_acs and heat_source_plan is not None:
            active_acs = {c.entity_id for c in heat_source_plan.commands if c.device_type == "ac" and c.active}
            heating_acs &= active_acs
        boiler_wait = radiators_blocked and not heating_acs
        if heat_source_plan is not None and heat_source_plan.reason == "boiler_waiting_ac_fallback":
            self._boiler_standin_acs[area_id] = heating_acs
        recovery_enabled = (
            climate_active
            and not waiting_for_data
            and not force_off
            and not window_open
            and not mold_prevention_effective
            and power_fraction >= 0.5
            and settings.get("ac_head_offset_enabled", False)
        )
        self._update_head_offset_recovery(
            room,
            heating_acs if recovery_enabled else set(),
            current_temp_raw if has_external_sensor else None,
            targets.heat,
        )

        # --- Residual heat transition tracking ---
        # After compressor constraints may have changed mode to IDLE.
        if climate_active and system_type:
            self._residual_tracker.update(
                area_id,
                mode,
                power_fraction,
                self._previous_modes.get(area_id, MODE_IDLE),
                q_residual=q_residual,
            )

        if not climate_active or waiting_for_data:
            self._adaptive_fan_trend.reset(area_id)
        if not climate_active:
            # Climate control disabled — do NOT send commands. A pinned valve is handed back
            # all the same with the room target, or the TRV could not regulate on its own (#413).
            mode = MODE_IDLE
            power_fraction = 0.0
            await self._async_release_valves(
                area_id,
                [d for d in room.get("devices", []) if d.get("entity_id") not in self.support_valves],
                hand_back=True,
            )
        elif waiting_for_data:
            mode = MODE_IDLE
            power_fraction = 0.0
            _LOGGER.debug(
                "Room '%s': waiting for first temperature reading or window state, skipping device control",
                area_id,
            )
        else:
            mold_aux_activated: set[str] = set()
            try:
                smart_ventilation_active = self._smart_ventilation_active(
                    area_id, room, mode, targets, current_temp, current_humidity, window_open, force_off
                )
                if smart_ventilation_active:
                    for device in control_room.get("devices", []):
                        if is_ac_type(device):
                            device["_roommind_smart_ventilation"] = room.get("smart_ventilation_fan_mode", "low")
                # The boiler state machine owns the hydraulic bypass at all
                # times. Sharing it with room control let the two fight over
                # the same valve (room setpoint vs. forced bypass setpoint).
                bypass_held = boiler_bypass_eids
                # An auxiliary DRY cycle must not receive OFF on every
                # coordinator tick before being re-commanded DRY.
                comfort_dry_requested = (
                    self._humidity_dry_requested(
                        area_id, room, current_temp, current_humidity, mode, window_open, force_off
                    )
                    if not mold_prevention_effective
                    else False
                )
                # A mold DRY session has its own finite lifetime in MoldManager.
                # At exit, restore only ACs that this coordinator actually moved
                # into DRY. Exclude them from the ordinary idle pass so that an
                # idle_action or saved auxiliary mode cannot mask (or duplicate)
                # the matching OFF/restoration command.
                mold_dry_restores: dict[str, str] = {}
                if not mold_prevention_effective:
                    owned = self._mold_dry_original_modes.get(area_id, {})
                    for ac_eid, (original_mode, original_room_mode) in list(owned.items()):
                        ac_state = self.hass.states.get(ac_eid)
                        if (
                            mode != MODE_IDLE
                            or comfort_dry_requested
                            or requested_hvac_mode != original_room_mode
                            or ac_state is None
                            or ac_state.state != "dry"
                        ):
                            # The physical/logical state was changed elsewhere
                            # or another controller is now responsible for it.
                            owned.pop(ac_eid, None)
                            continue
                        supported = ac_state.attributes.get("hvac_modes") or []
                        restore_mode = original_mode if original_mode in supported else "off"
                        if restore_mode in supported:
                            mold_dry_restores[ac_eid] = restore_mode
                        else:
                            owned.pop(ac_eid, None)
                    if not owned:
                        self._mold_dry_original_modes.pop(area_id, None)
                preserve_dry_acs = (
                    set(get_ac_eids(room.get("devices", [])))
                    if (mold_prevention_effective and mold_prevention_strategy == "dry" and not window_open)
                    or comfort_dry_requested
                    else set()
                )
                preserve_dry_acs.update(mold_dry_restores)
                # Radiators waiting for the boiler are closed outright: their
                # idle_action ("setback" keeps heat at target - offset) must
                # not leave a valve open while no hot water can arrive. "low"
                # devices still get their min-setpoint instead of OFF.
                for trv_eid in sorted((boiler_wait_eids | policy_closed_trvs | policy_off_acs) - cycling_eids):
                    await async_idle_device(
                        self.hass,
                        trv_eid,
                        control_room.get("devices", []),
                        area_id=area_id,
                        targets=None,  # closing setpoint = device minimum, not target - offset
                        force_off=True,
                    )
                    # A pinned valve would stay open through the closing setpoint (#413)
                    await self._async_release_valves(
                        area_id,
                        [d for d in control_room.get("devices", []) if d.get("entity_id") == trv_eid],
                        hand_back=False,
                    )
                await controller.async_apply(
                    mode,
                    targets,
                    # Below the boiler's minimum a valve counts as closed: the boiler would refuse to start or stop
                    valve_floor_pct=(
                        BOILER_VALVE_FLOOR_PERCENT
                        if settings.get("boiler_entity") and self._boiler_manager.heat_available
                        else 0.0
                    ),
                    power_fraction=power_fraction,
                    current_temp=current_temp,
                    exclude_eids=cycling_eids
                    | budget_blocked_acs
                    | bypass_held
                    | preserve_dry_acs
                    | boiler_wait_eids
                    | policy_closed_trvs
                    | policy_off_acs
                    | held_acs,
                    heating_boost_target=device_max_temp,
                    ac_heating_boost_target=ac_device_max_temp,
                    cooling_boost_target=device_min_temp,
                    heat_source_plan=heat_source_plan,
                    compressor_forced_on=compressor_forced_on or None,
                    compressor_forced_off=compressor_forced_off or None,
                    modulating_eids=modulating_acs or None,
                    force_off=force_off,
                    window_open=window_open,
                    fan_only_presence_home=bool(settings.get("presence_enabled", False) and not presence_away),
                    fan_only_schedule_active=fan_only_schedule_active,
                )
                await self._async_apply_night_fan_mode(area_id, room, mode, night_progress > 0)
                await self._async_apply_adaptive_fan(
                    area_id,
                    room,
                    mode,
                    night_progress > 0,
                    temperature=current_temp_raw if has_external_sensor else None,
                    target=targets.heat,
                    demand=power_fraction,
                    heating_acs=heating_acs - cycling_eids - preserve_dry_acs - compressor_forced_off,
                    blocked=window_open or force_off or presence_away or mold_prevention_effective,
                    excluded_eids=cycling_eids
                    | budget_blocked_acs
                    | preserve_dry_acs
                    | compressor_forced_off
                    | held_acs,
                )
                await self._async_apply_swing_policy(
                    area_id,
                    room,
                    mode,
                    night_progress > 0,
                    demand=power_fraction,
                    heating_acs=heating_acs,
                    blocked=window_open or force_off or presence_away or mold_prevention_effective,
                    excluded_eids=cycling_eids
                    | budget_blocked_acs
                    | preserve_dry_acs
                    | compressor_forced_off
                    | held_acs,
                )
                if mold_prevention_effective and mold_prevention_strategy == "dry" and not window_open:
                    # Unlike a persisted user DRY mode, prevention is an explicit
                    # automatic activation request. Respect compressor min-off and
                    # the cycle-scoped electrical budget before starting anything.
                    dry_acs: list[str] = []
                    already_running = False
                    for ac_eid in get_ac_eids(room.get("devices", [])):
                        ac_state = self.hass.states.get(ac_eid)
                        if (
                            ac_state is None
                            or is_held(ac_eid)
                            or "dry" not in (ac_state.attributes.get("hvac_modes") or [])
                        ):
                            continue
                        is_running = ac_state.state not in ("off", "unknown", "unavailable", "fan_only")
                        already_running = already_running or is_running
                        if not is_running and not self._compressor_manager.check_can_activate(ac_eid):
                            continue
                        dry_acs.append(ac_eid)
                    # Without a device to start (all held) nothing is reserved
                    budget_ok = bool(dry_acs or not held_acs) and self._power_budget_manager.request_heat_pump(
                        area_id,
                        self._ac_budget_w(area_id, "dry", float(room.get("heat_pump_power_watts", 0) or 0)),
                        already_running,
                    )
                    if budget_ok:
                        for ac_eid in dry_acs:
                            # Do not retransmit DRY on every coordinator tick.
                            # Some IR-based ACs treat identical commands as new
                            # actions, causing beeps or compressor interruptions.
                            ac_state = self.hass.states.get(ac_eid)
                            original_ac_mode = ac_state.state if ac_state is not None else None
                            if original_ac_mode != "dry":
                                if not await async_climate_call(
                                    self.hass,
                                    "set_hvac_mode",
                                    {"entity_id": ac_eid, "hvac_mode": "dry"},
                                    blocking=True,
                                    context=make_roommind_context(),
                                ):
                                    continue
                                if original_ac_mode not in (None, "unknown", "unavailable"):
                                    self._mold_dry_original_modes.setdefault(area_id, {}).setdefault(
                                        ac_eid, (original_ac_mode, requested_hvac_mode)
                                    )
                            mold_aux_activated.add(ac_eid)
                elif mold_dry_restores:
                    for ac_eid, restore_mode in mold_dry_restores.items():
                        if not await async_climate_call(
                            self.hass,
                            "set_hvac_mode",
                            {"entity_id": ac_eid, "hvac_mode": restore_mode},
                            blocking=True,
                            context=make_roommind_context(),
                        ):
                            continue
                        self._mold_dry_original_modes[area_id].pop(ac_eid, None)
                    if not self._mold_dry_original_modes.get(area_id):
                        self._mold_dry_original_modes.pop(area_id, None)
                        self._mold_restore_modes.pop(area_id, None)
                elif mold_restore_mode is not None:
                    # Prevention ended: restore the previous auxiliary state, but
                    # keep the request pending when a window or hard safety blocks
                    # it so the next coordinator tick can try again.
                    fan_window_allowed = mold_restore_mode == "fan_only" and room.get(
                        "keep_fan_only_on_window_open", True
                    )
                    restore_window_allowed = not window_open or fan_window_allowed
                    restored = False
                    if restore_window_allowed:
                        restore_candidates: list[str] = []
                        restore_already_running = False
                        for ac_eid in get_ac_eids(room.get("devices", [])):
                            ac_state = self.hass.states.get(ac_eid)
                            if (
                                ac_state is None
                                or is_held(ac_eid)
                                or mold_restore_mode not in (ac_state.attributes.get("hvac_modes") or [])
                            ):
                                continue
                            is_running = ac_state.state not in ("off", "unknown", "unavailable", "fan_only")
                            restore_already_running = restore_already_running or is_running
                            if (
                                mold_restore_mode == "dry"
                                and not is_running
                                and not self._compressor_manager.check_can_activate(ac_eid)
                            ):
                                continue
                            restore_candidates.append(ac_eid)

                        budget_ok = True
                        if mold_restore_mode == "dry" and restore_candidates:
                            budget_ok = self._power_budget_manager.request_heat_pump(
                                area_id,
                                self._ac_budget_w(area_id, "dry", float(room.get("heat_pump_power_watts", 0) or 0)),
                                restore_already_running,
                            )
                        if budget_ok:
                            for ac_eid in restore_candidates:
                                if not await async_climate_call(
                                    self.hass,
                                    "set_hvac_mode",
                                    {"entity_id": ac_eid, "hvac_mode": mold_restore_mode},
                                    blocking=True,
                                    context=make_roommind_context(),
                                ):
                                    continue
                                restored = True
                                if mold_restore_mode == "dry":
                                    mold_aux_activated.add(ac_eid)
                    if restored:
                        self._mold_restore_modes.pop(area_id, None)
                elif comfort_dry_requested:
                    for ac_eid in get_ac_eids(room.get("devices", [])):
                        ac_state = self.hass.states.get(ac_eid)
                        if (
                            ac_state is None
                            or is_held(ac_eid)
                            or "dry" not in (ac_state.attributes.get("hvac_modes") or [])
                        ):
                            continue
                        # fan_only -> dry starts the compressor too
                        if not is_compressor_active(ac_state) and not self._compressor_manager.check_can_activate(
                            ac_eid
                        ):
                            continue
                        if not self._power_budget_manager.request_heat_pump(
                            area_id,
                            self._ac_budget_w(area_id, "dry", float(room.get("heat_pump_power_watts", 0) or 0)),
                            ac_state.state not in ("off", "unknown", "unavailable", "fan_only"),
                        ):
                            continue
                        # Avoid repeating an already-applied comfort DRY mode.
                        if ac_state.state != "dry":
                            if not await async_climate_call(
                                self.hass,
                                "set_hvac_mode",
                                {"entity_id": ac_eid, "hvac_mode": "dry"},
                                blocking=True,
                                context=make_roommind_context(),
                            ):
                                continue
                        self._humidity_dry_started.setdefault(area_id, time.monotonic())
                elif requested_hvac_mode in ("dry", "fan_only"):
                    # Persisted auxiliary state is preservation-only; it must not
                    # power an AC back on after restart or an external power-off.
                    await async_apply_ac_auxiliary_mode(self.hass, room, window_open=window_open)
            except Exception:
                _LOGGER.warning(
                    "Room '%s': climate service call failed",
                    area_id,
                    exc_info=True,
                )
            # Update compressor group member states (always, even after failed apply).
            # Only devices the controller actually commanded on (service call
            # succeeded) or that are physically running count as active, otherwise
            # a blocked, idled or unreachable device would skip the group min-off.
            for eid in all_device_eids:
                if self._compressor_manager.get_group_for_entity(eid) is None:
                    continue
                if eid in cycling_eids:
                    continue
                if is_held(eid):
                    # It may still be finishing its minimum run: count what it really does.
                    self._track_member(eid, is_compressor_active(self.hass.states.get(eid)))
                elif eid in device_forced_off:
                    self._stop_member(eid)
                elif eid in compressor_forced_on:
                    # Verify device is actually running before tracking as active.
                    # If user manually turned it off, respect that.
                    # An "off" reading right after our own start is state lag (polling), not a
                    # manual switch-off: keep the min-run protection (#436).
                    self._track_member(
                        eid,
                        is_compressor_active(self.hass.states.get(eid))
                        or self._compressor_manager.recently_started(eid, COMPRESSOR_STATE_SETTLE_SECONDS),
                    )
                elif eid in mold_aux_activated:
                    self._compressor_manager.update_member(eid, True)
                elif mode != MODE_IDLE:
                    self._track_member(
                        eid,
                        eid in controller.commanded_on or is_compressor_active(self.hass.states.get(eid)),
                    )
                else:
                    self._stop_member(eid)

        # --- Cover/blind automatic control ---
        has_override = is_override_active(room)
        cover_result = await self._cover_orchestrator.async_process(
            area_id=area_id,
            room=room,
            targets=targets,
            mode=mode,
            current_temp=current_temp,
            outdoor_temp=self.outdoor_temp_effective,
            q_solar=self._current_q_solar,
            predicted_peak_temp=controller.predicted_peak_temp,
            has_override=has_override,
        )

        # Track valve actuation during normal heating (skip excluded entities)
        if mode == MODE_HEATING:
            excluded = set(room.get("valve_protection_exclude", []))
            excluded |= policy_closed_trvs  # a closed valve did not move: its protection cycle stays due
            heating_eids = [eid for eid in get_trv_eids(room.get("devices", [])) if eid not in excluded]
            self._valve_manager.record_heating(heating_eids)

        mpc_active = False
        if has_external_sensor:
            try:
                _acs_heat = check_acs_can_heat(self.hass, room)
                _ch, _cc = get_can_heat_cool(
                    room,
                    self.outdoor_temp_effective,
                    settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN),
                    settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                    acs_can_heat=_acs_heat,
                    override_active=is_override_active(room),
                )
                _T_out = (
                    self.outdoor_temp_effective
                    if self.outdoor_temp_effective is not None
                    else DEFAULT_OUTDOOR_TEMP_FALLBACK
                )
                mpc_active = is_mpc_active(
                    self._model_manager,
                    area_id,
                    _ch,
                    _cc,
                    current_temp or 20.0,
                    _T_out,
                    room_sides=get_can_heat_cool(room, acs_can_heat=_acs_heat),
                )
            except Exception:
                mpc_active = False

        display_mode, display_pf = await self._observe_and_train(
            area_id=area_id,
            room=room,
            settings=settings,
            current_temp_raw=current_temp_raw,
            mode=mode,
            power_fraction=power_fraction,
            window_open=window_open,
            raw_open=raw_open,
            q_residual=q_residual,
            shading_factor=shading_factor,
            q_occupancy=q_occupancy,
            has_external_sensor=has_external_sensor,
            heat_source_plan=heat_source_plan,
            climate_active=climate_active,
            # A stuck boiler heats no radiator either: not to be shown or learned as heating
            boiler_wait=boiler_wait
            or bool(self._boiler_manager.stuck and mode == MODE_HEATING and room_trv_eids and not heating_acs),
            track_mode=apply_control,
            compressor_forced_on=bool(compressor_forced_on),
            afterglow_plan=afterglow_plan,
        )

        room_state = self._build_room_state_dict(
            area_id=area_id,
            room=room,
            settings=settings,
            current_temp=current_temp,
            current_temp_raw=current_temp_raw,
            current_humidity=current_humidity,
            target_temp=target_temp,
            targets=targets,
            display_mode=display_mode,
            display_pf=display_pf,
            heat_source_plan=heat_source_plan,
            device_max_temp=device_max_temp,
            ac_device_max_temp=ac_device_max_temp,
            device_min_temp=device_min_temp,
            has_external_sensor=has_external_sensor,
            window_open=window_open,
            presence_away=presence_away,
            force_off=force_off,
            mode=mode,
            power_fraction=power_fraction,
            mold_risk_level=mold_risk_level,
            mold_surface_rh=mold_surface_rh,
            mold_prevention_active_room=mold_prevention_active_room,
            mold_prevention_strategy=mold_prevention_strategy if mold_prevention_active_room else None,
            shading_factor=shading_factor,
            q_occupancy=q_occupancy,
            cover_eids=cover_eids,
            cover_result=cover_result,
            mpc_active=mpc_active,
            compressor_protection_reason=compressor_protection_reason,
        )
        room_state["schedule_temp_warnings"] = schedule_temp_warnings
        room_state["target_reason"] = target_reason
        room_state["vacation_mold_boost"] = vacation_boost
        if (pet_targets := pet_targets_of(room, settings)) is not None:
            room_state["pet_heat_target"], room_state["pet_cool_target"] = pet_targets
        room_state["base_heat_target"] = base_targets.heat
        room_state["adaptive_comfort"] = (
            comfort.describe(base_targets, targets, current_temp) if comfort is not None else None
        )
        # Wants radiator heat but the boiler is not (yet) running: valves closed.
        # commanded_mode keeps the request (boiler demand); what the room is
        # actually doing, and what history records, is idle.
        room_state["boiler_wait"] = boiler_wait
        room_state["boiler_wait_reason"] = self._boiler_manager.wait_reason if boiler_wait else None
        if boiler_wait:
            room_state["mode"] = MODE_IDLE
            room_state["heating_power"] = 0
            room_state["device_setpoint"] = None
        preconditioning = bool(
            mpc_active
            and current_temp is not None
            and (
                (mode == MODE_HEATING and targets.heat is not None and current_temp >= targets.heat)
                or (mode == MODE_COOLING and targets.cool is not None and current_temp <= targets.cool)
            )
        )
        room_state["preconditioning_active"] = preconditioning
        if preconditioning:
            room_state["preconditioning_started_at"] = self._preconditioning_started_at.setdefault(area_id, time.time())
        else:
            self._preconditioning_started_at.pop(area_id, None)
            room_state["preconditioning_started_at"] = None
        room_state["window_open_minutes"] = window_open_minutes
        room_state["window_pending"] = window_pending
        if heat_source_plan is None and (window_open or window_pending):
            # Name the block instead of the generic "inactive"; an unresolved sensor is what holds release
            room_state["heat_source_reason"] = "window_pending" if window_pending else "window_open"
        room_state["window_impact_c"] = window_impact_c
        room_state["window_recovery_minutes"] = window_recovery_minutes
        room_state["window_recovery_progress"] = round(window_recovery_progress, 2)
        setback = 0.0 if target_reason == TARGET_REASON_PETS else night_progress
        room_state["night_mode_active"] = setback > 0
        room_state["night_setback_progress"] = round(setback, 2)
        room_state["smart_ventilation_active"] = self._smart_ventilation_until.get(area_id, 0) > time.monotonic()
        room_state["smart_ventilation_until"] = self._smart_ventilation_until.get(area_id)
        room_state["power_budget_blocked"] = bool(budget_blocked_acs)
        room_state["device_chain"] = self._device_chain(
            control_room,
            requested_mode,
            heat_source_plan,
            [
                ("power_budget", budget_blocked_acs),
                ("start_margin", margin_acs),
                ("compressor", compressor_forced_off | compressor_idled),
                ("valve_exercise", cycling_eids),
                ("boiler_waiting", boiler_wait_eids),
            ],
            policy_off_acs | policy_closed_trvs,
            force_off=force_off,
            window_open=window_open,
        )
        changed = self._heat_source_changed_at.get(area_id)
        room_state["heat_source_changed_at"] = (
            None if changed is None else round(time.time() - (time.monotonic() - changed))
        )
        # What the room asks for, before holds, budget and compressor protection limit it
        room_state["requested_mode"] = requested_mode
        room_state["requested_power"] = round(requested_power * 100) if requested_mode != MODE_IDLE else 0
        forecast = self._prediction_forecasts.get(area_id, [])
        room_state["predicted_temp"] = forecast[-1]["temp"] if forecast else None
        planned_at: float | None = None
        if controller.last_plan:
            for index, action in enumerate(controller.last_plan.actions):
                if action in (MODE_HEATING, MODE_COOLING):
                    planned_at = time.time() + index * controller.last_plan.dt_minutes * 60
                    break
        room_state["preconditioning_planned_at"] = planned_at
        # A room waiting for the boiler is not running anything: no long-run or
        # target-not-reached alarms for time spent with its valves closed.
        anomalies = self._room_anomalies(
            area_id, room, current_temp, current_humidity, base_targets, MODE_IDLE if boiler_wait else mode
        )
        room_state["anomalies"] = anomalies
        airing = airing_recommended(
            current_temp,
            current_humidity,
            self.outdoor_temp_effective,
            self.outdoor_humidity,
            mold_surface_rh,
            area_id in self._airing_rooms,
        )
        if airing:
            self._airing_rooms.add(area_id)
        else:
            self._airing_rooms.discard(area_id)
        room_state["airing_recommended"] = airing
        exposure = self._mold_exposure.get(area_id)
        room_state["mold_exposure_hours_7d"] = exposure
        room_state["mold_prevention_reason"] = mold_prevention_reason
        # A wall humid for a day or more this week although something could dry it: not a control problem
        can_dry = any(
            "dry" in ((state.attributes.get("hvac_modes") or []) if state else [])
            for state in (self.hass.states.get(eid) for eid in get_ac_eids(room.get("devices", [])))
        )
        room_state["humidity_problem"] = (
            "persistent"
            if (exposure or 0.0) >= MOLD_EXPOSURE_HIGH_HOURS
            and settings.get("mold_prevention_enabled")
            and mold_estimate_reliable
            and (can_dry or self._dehumidifier_manager.suppress_ac_dry(area_id))
            else None
        )
        room_state["indoor_abs_humidity"] = (
            round(absolute_humidity(current_temp, current_humidity), 1)
            if current_temp is not None and current_humidity is not None
            else None
        )
        # Report observed dehumidification, not just the comfort policy's
        # requested state. Mold prevention drives physical DRY separately from
        # the room's persisted HVAC mode, which may intentionally remain OFF.
        room_state["humidity_action"] = (
            "dehumidifying" if ac_is_in_mode(self.hass.states, room.get("devices", []), "dry") else "idle"
        )
        room_state["dehumidifier"] = self._dehumidifier_manager.room_status(area_id)
        if any(d["action"] == "drying" and d["state"] == "on" for d in room_state["dehumidifier"]["devices"]):
            room_state["humidity_action"] = "dehumidifying"
        room_state["active_profile"] = room.get("active_profile", "")
        history, data_quality = self._comfort_history_now(area_id, room, room_state, current_temp_raw)
        room_state["comfort_score"] = calculate_comfort_score(
            current_temp=current_temp,
            heat_target=targets.heat,
            cool_target=targets.cool,
            humidity=current_humidity,
            humidity_target=self._humidity_target(room),
            window_open=window_open,
            mold_risk_level=mold_risk_level,
            anomalies=anomalies,
            mold_surface_rh=mold_surface_rh,
            air_bad_reason=air_bad_reason,
            history=history,
            data_quality=data_quality,
            base_heat_target=base_targets.heat,
            adaptive=room_state["adaptive_comfort"],
        )
        return room_state

    def _comfort_history_now(
        self, area_id: str, room: dict, state: dict, current_temp_raw: float | None
    ) -> tuple[ComfortHistorySummary, dict]:
        """Record this cycle into the room's comfort history; its summary and data quality."""
        now = time.time()
        history = self._comfort_history.setdefault(area_id, ComfortHistory())
        temp = state.get("current_temp")
        sensor_id = room.get("temperature_sensor")
        stale = temp is not None and current_temp_raw is None  # the dropout cache stands in
        sensor = self.hass.states.get(sensor_id) if sensor_id else None
        reported = getattr(sensor, "last_reported", None) or getattr(sensor, "last_updated", None)
        if isinstance(reported, datetime) and not stale:
            stale = (dt_util.utcnow() - reported).total_seconds() > COMFORT_SENSOR_STALE_MINUTES * 60
        counted = not (
            temp is None
            or state.get("window_open")
            or state.get("window_pending")
            or state.get("force_off")
            or room.get("is_outdoor")
            or not room.get("climate_control_enabled", True)
        )
        if counted and temp is not None and not stale:  # a held or frozen reading is no history
            # The same targets the score judges by: an overheated heat-only room is still too warm
            history.add(now, float(temp), state.get("heat_target"), state.get("cool_target"))
        summary = history.summary(now)
        quality = comfort_data_quality(
            current_temp=temp,
            has_external_sensor=bool(sensor_id),
            stale=stale,
            counted=counted,
            history_minutes=summary.minutes,
            humidity=state.get("current_humidity"),
        )
        return summary, quality

    async def _observe_and_train(
        self,
        *,
        area_id: str,
        room: dict,
        settings: dict,
        current_temp_raw: float | None,
        mode: str,
        power_fraction: float,
        window_open: bool,
        raw_open: bool,
        q_residual: float,
        shading_factor: float | None,
        q_occupancy: float,
        has_external_sensor: bool,
        heat_source_plan: Any | None,
        climate_active: bool,
        boiler_wait: bool = False,
        track_mode: bool = True,
        compressor_forced_on: bool = False,
        afterglow_plan: Any | None = None,
    ) -> tuple[str, float]:
        """Observe device state, train EKF, compute display mode.

        Returns (display_mode, display_pf).
        """
        # observed_mode/observed_pf: only populated when climate control is off
        observed_mode: str | None = None
        observed_pf = 0.0

        if not climate_active:
            # Climate control disabled (learn-only) — observe device state
            # for training and display.
            observed_mode, observed_pf = self._observe_device_action(room)
            if observed_mode is None and self._devices_lack_hvac_action(room):
                # No hvac_action on any device — fall back to temp-vs-setpoint
                # inference for approximate training (better than skipping).
                # Don't infer for other None reasons (conflicts, unavailable).
                inferred = self._infer_device_mode(room)
                observed_mode = inferred
                observed_pf = 1.0 if inferred != MODE_IDLE else 0.0
            if observed_mode is not None and observed_mode != MODE_IDLE:
                _LOGGER.debug(
                    "Room '%s': device self-regulating (%s), using for training",
                    area_id,
                    observed_mode,
                )

        # For Managed Mode rooms, observe actual device state for display + training.
        # The controller's mode is "intent" (device told to heat), but the device
        # self-regulates and may be idle at setpoint.  See #69.
        managed_display_mode: str | None = None
        managed_display_pf = 0.0
        if climate_active and not has_external_sensor:
            obs_mode, obs_pf = self._observe_device_action(room)
            if obs_mode is not None:
                managed_display_mode = obs_mode
                managed_display_pf = obs_pf
            else:
                managed_display_mode = self._infer_device_mode(room)
                managed_display_pf = 1.0 if managed_display_mode != MODE_IDLE else 0.0

        # Determine mode for EKF training: use observed device state when
        # RoomMind doesn't directly control the device (see #36, #69).
        if climate_active:
            if has_external_sensor:
                # Full Control: controller's commanded mode is truth
                ekf_mode: str | None = mode
                ekf_pf = power_fraction
                # When heat source orchestration is active, adjust ekf_pf to
                # reflect the actual power delivered (not all devices may be
                # heating).  Use the mean of per-device power_fractions so the
                # EKF learns an accurate aggregated beta_h.
                if heat_source_plan is not None and heat_source_plan.commands:
                    ekf_pf = sum(c.power_fraction for c in heat_source_plan.commands) / len(heat_source_plan.commands)
            else:
                # Managed Mode: device self-regulates, use observed/inferred
                # state to avoid training "always heating" (#69).
                ekf_mode = managed_display_mode
                ekf_pf = managed_display_pf
        else:
            ekf_mode = observed_mode  # may be None → skip training
            ekf_pf = observed_pf

        # --- Observation-based corrections on the training mode (#150, #241) ---
        # Ghost-heating guard: in Full Control the controller's commanded mode
        # can diverge from what the device actually does.  Near target with
        # setpoint_mode="direct" a device's internal hysteresis can block
        # firing even while RoomMind commands heating/cooling.  Without this
        # guard the EKF receives a heating/cooling label for a period where no
        # energy actually entered the room, which drives alpha toward its
        # upper bound via cross-covariance with a negative innovation.
        # We only override to idle when all active devices unambiguously
        # report idle/off — heating/cooling observations keep the commanded
        # power_fraction so MPC throttling (e.g. pf=0.3) is preserved.
        q_residual_training = q_residual
        # A pinned valve heats whatever its TRV reports; the TRVZB says idle once its own sensor is warm
        valve_held = ekf_mode == MODE_HEATING and any(
            held_opening(eid) for eid in get_valve_entities(room.get("devices", []))
        )
        if climate_active and has_external_sensor and ekf_mode in (MODE_HEATING, MODE_COOLING) and not valve_held:
            obs_mode, _ = self._observe_device_action(room)
            if obs_mode == MODE_IDLE:
                _LOGGER.debug(
                    "Room '%s': ghost-heating guard — commanded %s but devices idle, training as idle",
                    area_id,
                    ekf_mode,
                )
                ekf_mode = MODE_IDLE
                ekf_pf = 0.0
                q_residual_training = 0.0

        # Delivered power as the training label (not the commanded one): a TRV's own
        # P band or an AC's control loop runs at (nearly) full output from pf ~0.1 on,
        # so commanded-pf labels inflated beta_h 3-30x in the upstream simulation.
        if climate_active and has_external_sensor and ekf_mode in (MODE_HEATING, MODE_COOLING):
            ekf_pf = self._delivered_training_power(room, ekf_mode, ekf_pf, heat_source_plan)

        # Zero-power normalization: heat source orchestration may yield
        # mean(pf)=0 while the commanded mode is still heating/cooling.
        # Without this the predict step inflates Q_BETA_H through a zero
        # Jacobian (F[0][2]=pf=0) — variance grows without an observable
        # signal and destabilises the alpha↔beta coupling.  Downgrade to idle
        # for a consistent training batch.
        if ekf_mode in (MODE_HEATING, MODE_COOLING) and ekf_pf == 0.0:
            ekf_mode = MODE_IDLE
            q_residual_training = 0.0

        # Radiators waiting for the boiler deliver no heat.  Training them as
        # "heating" drives Q_heat to its floor and the MPC then runs every
        # valve at 100% forever.  Rooms with an AC may still be heating.
        if boiler_wait and ekf_mode == MODE_HEATING:
            ekf_mode = MODE_IDLE
            ekf_pf = 0.0
            q_residual_training = 0.0

        # Update thermal model with observation (EKF online learning).
        # The filter must NOT train with a degenerate outdoor fallback (e.g.
        # using room temp when the sensor is unavailable): F[0][1] collapses
        # toward 0, alpha drifts under process noise and eventually pegs at
        # the upper bound (see #301).  Skip the update — and flush any
        # accumulated batch — when no real outdoor source is available.
        learning_disabled = settings.get("learning_disabled_rooms", [])
        # A suspended AC delivers nothing the model could recognise, and some units
        # (no hvac_action) would be trained as heating while they only blow air.
        energy_held = any(is_held(eid) for eid in get_ac_eids(room.get("devices", [])))
        # Nor does heat from a radiator opened for the boiler come from this room's commands
        support_heat = time.monotonic() < self._support_heat_until.get(area_id, 0.0)
        learning_active = area_id not in learning_disabled and not energy_held and not support_heat
        if learning_active and current_temp_raw is not None and self.outdoor_temp_effective is not None:
            can_heat, can_cool = get_can_heat_cool(room, acs_can_heat=check_acs_can_heat(self.hass, room))
            self._ekf_training.process(
                source_fractions=self._source_training_fractions(room, ekf_mode, ekf_pf, heat_source_plan),
                area_id=area_id,
                current_temp=current_temp_raw,
                T_outdoor=self.outdoor_temp_effective,
                ekf_mode=ekf_mode,
                ekf_pf=ekf_pf,
                window_open=window_open,
                raw_open=raw_open,
                q_residual=q_residual_training,
                shading_factor=shading_factor if shading_factor is not None else 0.0,
                q_solar=self._current_q_solar,
                can_heat=can_heat,
                can_cool=can_cool,
                dt_minutes=UPDATE_INTERVAL / 60.0,
                q_occupancy=q_occupancy,
                window_confirmed=self._window_manager.confirmed_open(area_id),
            )
            self._model_inputs.note(
                area_id,
                mode=ekf_mode,
                power=ekf_pf,
                solar=self._current_q_solar * (shading_factor if shading_factor is not None else 0.0),
                residual=q_residual_training,
                occupancy=q_occupancy,
                # Certainly closed: no open window or delay, and every sensor reports right now
                # (a dropout keeps the last reading for control; the backtest must not trust it)
                window_closed=not window_open
                and not raw_open
                and all(
                    state not in (None, "unavailable", "unknown", "on")
                    for state in self._read_window_states(room).values()
                ),
            )
        else:
            self._ekf_training.clear(area_id)
            self._model_inputs.unusable(area_id)

        # Sensor lag after a stop on stored heat (afterglow control): the actual transition of the
        # final mode, after windows, holds and the boiler gate changed what the controller chose
        if track_mode and afterglow_plan is not None:
            if mode == MODE_HEATING:
                self._afterglow_reading.clear(area_id)
            elif (
                self._previous_modes.get(area_id, MODE_IDLE) == MODE_HEATING
                and current_temp_raw is not None
                # Only a plan that stopped the run predicts its afterglow (not one a gate overrode)
                and afterglow_plan.actions[:1] != [MODE_HEATING]
            ):
                self._afterglow_reading.note_stop(
                    area_id, current_temp_raw, afterglow_plan.temperatures, afterglow_plan.dt_minutes
                )
        elif afterglow_plan is None:
            self._afterglow_reading.clear(area_id)

        # Update mode-start tracking for min-run enforcement in the next cycle.
        # A cycle superseded by a manual command applied nothing: keep tracking.
        if track_mode:
            _prev_mode = self._previous_modes.get(area_id, MODE_IDLE)
            if mode != MODE_IDLE and _prev_mode != mode:
                self._mode_on_since[area_id] = time.time()
            elif mode == MODE_IDLE:
                self._mode_on_since.pop(area_id, None)
            self._previous_modes[area_id] = mode

        if has_external_sensor:
            self._observe_head_offsets(room, current_temp_raw, mode)

        # After the mode tracking: learning code never stands between a cycle and its bookkeeping
        if track_mode and not energy_held and not support_heat:
            self._step_residual_learner(
                area_id=area_id,
                room=room,
                settings=settings,
                mode=mode,
                power_fraction=power_fraction,
                current_temp_raw=current_temp_raw,
                window_open=window_open,
                raw_open=raw_open,
                shading_factor=shading_factor,
                q_occupancy=q_occupancy,
                has_external_sensor=has_external_sensor,
                heat_source_plan=heat_source_plan,
                climate_active=climate_active,
                boiler_wait=boiler_wait,
                compressor_forced_on=compressor_forced_on,
            )
        else:
            # Superseded by a manual command, a held device or support heat: this cycle cannot be learned from
            self._residual_learner.remove_room(area_id)
            self._afterglow_reading.remove_room(area_id)

        # Compute display mode: show actual device state when RoomMind doesn't
        # directly control the device, without affecting internal tracking
        # (residual heat, valve actuation, _previous_modes).  See #36, #69.
        if climate_active:
            if has_external_sensor:
                # Full Control: controller's mode is authoritative
                display_mode = mode
                display_pf = power_fraction
            else:
                # Managed Mode: show observed/inferred device state (#69)
                display_mode = managed_display_mode if managed_display_mode is not None else mode
                display_pf = managed_display_pf if managed_display_mode is not None else power_fraction
        else:
            if observed_mode is not None and observed_mode != MODE_IDLE:
                display_mode = observed_mode
                display_pf = observed_pf
            elif observed_mode is None:
                display_mode = self._infer_device_mode(room)
                display_pf = 1.0 if display_mode != MODE_IDLE else 0.0
            else:
                display_mode = MODE_IDLE
                display_pf = 0.0

        return display_mode, display_pf

    def _smart_ventilation_active(
        self,
        area_id: str,
        room: dict,
        mode: str,
        targets: TargetTemps,
        current_temp: float | None,
        current_humidity: float | None,
        window_open: bool,
        force_off: bool,
    ) -> bool:
        """Dry the AC coil with the fan briefly after a completed cooling cycle.

        The fan re-evaporates the condensate on the coil into the room, so it
        runs only while the room air is dry enough to absorb it harmlessly;
        in a humid room it would undo the dehumidification of the cycle.
        (Replaces the former ``smart_ventilation_min_humidity`` lower bound.)
        """
        now = time.monotonic()
        until = self._smart_ventilation_until.get(area_id, 0.0)
        if until <= now:
            self._smart_ventilation_until.pop(area_id, None)
            completed_cooling = self._previous_modes.get(area_id) == MODE_COOLING and mode == MODE_IDLE
            cool_target = targets.cool
            humidity_ok = current_humidity is not None and current_humidity <= float(
                room.get("smart_ventilation_max_humidity", 55.0)
            )
            temp_ok = (
                current_temp is not None
                and cool_target is not None
                and current_temp <= cool_target + float(room.get("smart_ventilation_max_temp_delta", 0.5))
            )
            if (
                room.get("smart_ventilation_enabled", False)
                and completed_cooling
                and humidity_ok
                and temp_ok
                and not window_open
                and not force_off
            ):
                until = now + int(room.get("smart_ventilation_minutes", 15)) * 60
                self._smart_ventilation_until[area_id] = until
        return until > now and not window_open and not force_off

    def _humidity_target(self, room: dict) -> float | None:
        """Return the humidity target selected for the room, profile or season."""
        return room_humidity_target(room, current_season(self.hass))

    def _humidity_dry_requested(
        self,
        area_id: str,
        room: dict,
        current_temp: float | None,
        humidity: float | None,
        mode: str,
        window_open: bool,
        force_off: bool,
    ) -> bool:
        """Request AC dry mode only when it does not conflict with thermal control."""
        target = self._humidity_target(room)
        # Humidity comfort is an explicit per-room opt-in, so a room the user
        # switched OFF (no heating/cooling) may still be dried. Manual DRY /
        # fan-only keep the AC untouched, and a sleeping room stays quiet.
        blocked = force_off and room.get("room_hvac_mode") != "off"
        quiet_night = night_phase(room, dt_util.now(), 0) == "night"
        if (
            self._dehumidifier_manager.suppress_ac_dry(area_id)
            or target is None
            or humidity is None
            or current_temp is None
            or mode != MODE_IDLE
            or window_open
            or blocked
            or quiet_night
        ):
            self._humidity_dry_started.pop(area_id, None)
            return False
        if self._mold_manager.dry_retry_blocked(area_id):
            self._humidity_dry_started.pop(area_id, None)
            return False
        now = time.monotonic()
        started = self._humidity_dry_started.get(area_id)
        stop_temp = max(
            MOLD_PREVENTION_DRY_STOP_TEMPERATURE,
            float(room.get("humidity_dry_min_temperature", DEFAULT_MOLD_PREVENTION_DRY_MIN_TEMPERATURE)) - 1.0,
        )
        if started is not None and (current_temp <= stop_temp or now - started >= MOLD_PREVENTION_MAX_RUN_MINUTES * 60):
            self._humidity_dry_started.pop(area_id, None)
            self._humidity_dry_retry_after[area_id] = now + MOLD_PREVENTION_RETRY_MINUTES * 60
            return False
        if now < self._humidity_dry_retry_after.get(area_id, 0):
            return False
        if started is not None and current_temp > stop_temp and humidity > target + 2.0:
            return True
        if started is not None:
            self._humidity_dry_started.pop(area_id, None)
            return False
        if current_temp < float(room.get("humidity_dry_min_temperature", DEFAULT_MOLD_PREVENTION_DRY_MIN_TEMPERATURE)):
            return False
        tolerance = max(0.0, float(room.get("humidity_tolerance", 5.0) or 0))
        multiplier = {"comfort": 0.5, "balanced": 1.0, "energy": 1.5}.get(
            room.get("humidity_priority", "balanced"), 1.0
        )
        return humidity >= target + tolerance * multiplier

    def _room_anomalies(
        self,
        area_id: str,
        room: dict,
        current_temp: float | None,
        humidity: float | None,
        targets: TargetTemps,
        mode: str,
    ) -> list[dict[str, str]]:
        """Detect actionable room anomalies without generating noisy alerts."""
        if not room.get("anomaly_detection_enabled", True):
            return []
        anomalies: list[dict[str, str]] = []
        sensor_id = room.get("temperature_sensor", "")
        sensor_state = self.hass.states.get(sensor_id) if sensor_id else None
        stale = self._room_sensor_is_stale(room)
        # Home Assistant may still be restoring entity state when RoomMind
        # starts.  Match the control startup guard so a stale historical
        # timestamp cannot immediately create a false sensor repair.
        if (
            sensor_id
            and not self._in_startup_grace_period()
            and (sensor_state is None or sensor_state.state in ("unknown", "unavailable") or stale)
        ):
            anomalies.append(
                {"type": "sensor_stale", "message": "Il sensore di temperatura non sta aggiornando i dati."}
            )
        target = targets.heat if mode == MODE_HEATING else targets.cool if mode == MODE_COOLING else None
        error = abs(current_temp - target) if current_temp is not None and target is not None else 0.0
        started_at = self._mode_on_since.get(area_id)
        run_minutes = (time.time() - started_at) / 60 if started_at else 0.0
        if any(is_held(eid) for eid in get_ac_eids(room.get("devices", []))):
            run_minutes = 0.0  # The missing output is requested, not a fault
        max_run = float(room.get("anomaly_max_run_minutes", 240) or 240)
        if mode in (MODE_HEATING, MODE_COOLING) and run_minutes >= max_run:
            anomalies.append({"type": "long_run", "message": "Il climatizzatore e attivo da molto tempo."})
        if (
            mode in (MODE_HEATING, MODE_COOLING)
            and run_minutes >= 30
            and error >= float(room.get("anomaly_target_error_c", 1.5) or 1.5)
        ):
            anomalies.append({"type": "target_not_reached", "message": "La stanza non sta raggiungendo il setpoint."})
        humidity_target = self._humidity_target(room)
        if humidity_target is not None and humidity is not None and humidity > humidity_target + 15:
            anomalies.append({"type": "humidity_high", "message": "Umidita molto sopra il valore desiderato."})
        return anomalies

    async def _async_apply_night_fan_mode(self, area_id: str, room: dict, mode: str, night_active: bool) -> None:
        """Apply the night/profile fan setting once per transition and restore it after."""
        if mode not in (MODE_HEATING, MODE_COOLING):
            return
        profile = active_profile(room)
        desired = str(
            room.get("night_fan_mode")
            if night_active
            else (profile or {}).get("fan_mode", room.get("room_fan_mode") or "")
        )
        adaptive = {
            d["entity_id"]
            for d in room.get("devices", [])
            if is_ac_type(d) and (d.get("adaptive_heating_fan", False) or d.get("max_fan_mode"))
        }
        # Disabling the option must restore the existing room fan policy,
        # even if a different AC has already populated the legacy room cache.
        retired = [key for key in self._adaptive_fan_attempts if key[0] == area_id and key[1] not in adaptive]
        if retired:
            self._night_fan_modes.pop(area_id, None)
            for key in retired:
                self._adaptive_fan_attempts.pop(key, None)
        if not desired or self._night_fan_modes.get(area_id) == desired or self.adaptive_fan_is_held(area_id):
            return  # A speed picked by hand holds; the night speed follows once the hold ends
        applied = False
        for entity_id in get_ac_eids(room.get("devices", [])):
            if entity_id in adaptive:
                continue  # Opted-in ACs have a single fan-policy owner below.
            state = self.hass.states.get(entity_id)
            if state is None or desired not in (state.attributes.get("fan_modes") or []):
                continue
            if await async_climate_call(
                self.hass,
                "set_fan_mode",
                {"entity_id": entity_id, "fan_mode": desired},
                blocking=True,
                context=make_roommind_context(),
            ):
                applied = True
        if applied:
            self._night_fan_modes[area_id] = desired

    def hold_swing_policy(self, area_id: str) -> None:
        """Give an explicit RoomMind swing selection precedence for two hours."""
        self._swing_manual_until[area_id] = time.monotonic() + MANUAL_HOLD_SECONDS

    async def _async_apply_swing_policy(
        self,
        area_id: str,
        room: dict,
        mode: str,
        night_active: bool,
        *,
        demand: float,
        heating_acs: set[str],
        blocked: bool,
        excluded_eids: set[str],
    ) -> None:
        """Reconcile opt-in louver settings only during actual thermal operation."""
        now = time.monotonic()
        if not night_active and now >= self._swing_manual_until.get(area_id, 0):
            await self._async_restore_day_swing(area_id, room)
        if (
            blocked
            or demand <= 0
            or mode not in (MODE_HEATING, MODE_COOLING)
            or now < self._swing_manual_until.get(area_id, 0)
        ):
            return
        key = "heating_swing_mode" if mode == MODE_HEATING else "cooling_swing_mode"
        devices = [
            d
            for d in room.get("devices", [])
            if is_ac_type(d) and (d.get(key) or (night_active and d.get("night_swing_mode")))
        ]
        if not devices:
            return
        _, _, powers = self._energy_manager.read_power_breakdown(room)
        for device in devices:
            eid = device["entity_id"]
            if eid in excluded_eids or (mode == MODE_HEATING and eid not in heating_acs):
                continue
            state = self.hass.states.get(eid)
            physical_mode = "heat" if mode == MODE_HEATING else "cool"
            if state is None or state.state != physical_mode:
                continue
            action = state.attributes.get("hvac_action")
            if action is not None and action != ("heating" if mode == MODE_HEATING else "cooling"):
                continue
            # Hisense reports no hvac_action: use available power feedback to avoid
            # fighting the firmware when the compressor is idle or defrosting.
            if action is None and (
                (eid in powers and powers[eid] < HEAD_OFFSET_RUNNING_W)
                or (device.get("power_sensor_entity_id") and eid not in powers)
            ):
                continue
            desired = (device.get("night_swing_mode") if night_active else None) or device.get(key)
            if not desired or desired not in (state.attributes.get("swing_modes") or []):
                continue
            if state.attributes.get("swing_mode") == desired:
                continue
            attempt_key = (area_id, eid)
            previous = self._swing_attempts.get(attempt_key)
            if previous and now - previous[0] < MIN_CHANGE_SECONDS:
                continue
            self._swing_attempts[attempt_key] = (now, desired)
            try:
                sent = await async_climate_call(
                    self.hass,
                    "set_swing_mode",
                    {"entity_id": eid, "swing_mode": desired},
                    blocking=True,
                    context=make_roommind_context(),
                )
            except Exception:
                _LOGGER.warning("Swing policy command failed for %s", eid, exc_info=True)
                continue
            # A night swing on a device without a day swing would otherwise stay after the night
            if sent and night_active and not device.get(key) and (area_id, eid) not in self._swing_before_night:
                self._swing_before_night[(area_id, eid)] = (state.attributes.get("swing_mode"), desired)

    async def _async_restore_day_swing(self, area_id: str, room: dict) -> None:
        """After the night, put back the swing a device had before RoomMind wrote the night swing."""
        for (aid, eid), (before, written) in list(self._swing_before_night.items()):
            if aid != area_id:
                continue
            device = next((d for d in room.get("devices", []) if d.get("entity_id") == eid), None)
            state = self.hass.states.get(eid)
            if device is not None and (state is None or state.state not in ("heat", "cool")):
                continue  # off or unavailable: wait until it runs again
            del self._swing_before_night[(aid, eid)]
            if device is None or state is None:
                continue
            day = device.get("heating_swing_mode" if state.state == "heat" else "cooling_swing_mode")
            attrs = state.attributes
            # A day swing, a change by the user, or a value the device no longer offers: leave it
            if (
                day
                or attrs.get("swing_mode") != written
                or not before
                or before not in (attrs.get("swing_modes") or [])
            ):
                continue
            try:
                await async_climate_call(
                    self.hass,
                    "set_swing_mode",
                    {"entity_id": eid, "swing_mode": before},
                    blocking=True,
                    context=make_roommind_context(),
                )
            except Exception:
                _LOGGER.warning("Swing restore failed for %s", eid, exc_info=True)

    def hold_adaptive_fan(self, area_id: str) -> None:
        """An explicit RoomMind fan-speed selection pauses the adaptive policy."""
        self._adaptive_fan_manual_until[area_id] = time.monotonic() + MANUAL_HOLD_SECONDS

    def adaptive_fan_is_held(self, area_id: str) -> bool:
        """Whether a recent manual fan request still takes precedence."""
        return time.monotonic() < self._adaptive_fan_manual_until.get(area_id, 0)

    async def _async_apply_adaptive_fan(
        self,
        area_id: str,
        room: dict,
        mode: str,
        night_active: bool,
        *,
        temperature: float | None,
        target: float | None,
        demand: float,
        heating_acs: set[str],
        blocked: bool,
        excluded_eids: set[str],
    ) -> None:
        """Only change fan speed on an already-running, opted-in AC.

        Keep night/profile settings above adaptive control; no HVAC mode,
        power, swing or setpoint changes are performed here.
        """
        opted_in = {
            d["entity_id"]: d
            for d in room.get("devices", [])
            if is_ac_type(d) and (d.get("adaptive_heating_fan", False) or d.get("max_fan_mode"))
        }
        if not opted_in or blocked or mode not in (MODE_HEATING, MODE_COOLING):
            self._adaptive_fan_trend.reset(area_id)
            return
        now = time.monotonic()
        profile = active_profile(room)
        night_or_profile = night_active or bool(profile)
        manual_hold = self.adaptive_fan_is_held(area_id)
        active = {
            entity_id
            for entity_id in opted_in
            if entity_id not in excluded_eids
            and (state := self.hass.states.get(entity_id)) is not None
            and state.state == ("heat" if mode == MODE_HEATING else "cool")
            and state.attributes.get("hvac_action") not in ("defrost", "defrosting", "idle", "off")
        }
        adaptive = (
            mode == MODE_HEATING
            and temperature is not None
            and target is not None
            and demand > 0
            and not night_or_profile
            and not manual_hold
        )
        eligible = (
            {eid for eid in active & heating_acs if opted_in[eid].get("adaptive_heating_fan", False)}
            if adaptive
            else set()
        )
        if eligible and temperature is not None:
            rate = self._adaptive_fan_trend.update(area_id, now, temperature)
        else:
            self._adaptive_fan_trend.reset(area_id)
            rate = None
        for entity_id in sorted(active):
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            if mode == MODE_HEATING and (entity_id not in heating_acs or demand <= 0):
                continue
            speeds = state.attributes.get("fan_modes") or []
            physical = state.attributes.get("fan_mode")
            key = (area_id, entity_id)
            previous = self._adaptive_fan_attempts.get(key)
            if previous and previous[1] == physical:
                # Acknowledged: a later change of speed is a new drift, not a device refusing it
                previous = self._adaptive_fan_attempts[key] = (previous[0], None, previous[2])
            if manual_hold:
                continue  # The user's speed holds, at night and in a profile too
            if entity_id in eligible and temperature is not None and target is not None:
                policy = "adaptive"
                # Use the device's own names. The real ultra_low/ultra_high speeds
                # are not confirmed, so adaptive and capped choices skip them.
                desired = choose_heating_fan_mode(
                    speeds,
                    temperature=temperature,
                    target=target,
                    demand=demand,
                    rise_per_hour=rate,
                    previous=physical,
                )
            else:
                policy = "night" if night_active else "profile" if profile else "normal"
                desired = (
                    room.get("night_fan_mode")
                    if night_active
                    else (profile or {}).get("fan_mode", room.get("room_fan_mode") or "")
                )
                if desired and (night_active or profile):
                    desired = fan_mode_to_physical(tuple(speeds), desired)
            desired = capped_fan_mode(speeds, desired, opted_in[entity_id].get("max_fan_mode"), physical)
            if not desired or desired not in speeds or desired == physical:
                continue
            # Night/profile transitions take precedence, while all adaptive
            # writes and repeated retries are limited to one per five minutes.
            if previous:
                elapsed = now - previous[0]
                transition = policy in ("night", "profile") and policy != previous[2]
                # A device that did not acknowledge the same requested speed
                # may be in an internal protection cycle. Avoid repeated beeps.
                cooldown = MIN_CHANGE_SECONDS * 3 if previous[1] == desired else MIN_CHANGE_SECONDS
                if elapsed < cooldown and not transition:
                    continue
            self._adaptive_fan_attempts[key] = (now, desired, policy)
            try:
                await async_climate_call(
                    self.hass,
                    "set_fan_mode",
                    {"entity_id": entity_id, "fan_mode": desired},
                    blocking=True,
                    context=make_roommind_context(),
                )
            except Exception:
                # A fan-speed failure must not interrupt the HVAC control cycle.
                _LOGGER.warning("Adaptive fan command failed for %s", entity_id, exc_info=True)

    def _device_chain(
        self,
        room: dict,
        requested_mode: str,
        plan: HeatSourcePlan | None,
        waits: list[tuple[str, set[str]]],
        parked: set[str],
        *,
        force_off: bool = False,
        window_open: bool = False,
    ) -> list[dict]:
        """Per climate device: what RoomMind asks, why it holds it back, what it last sent, what the device reports."""
        devices = [d for d in room.get("devices", []) if d.get("type") in ("ac", "trv")]
        if not devices:
            return []
        _, _, powers = self._energy_manager.read_power_breakdown(room)
        plan_active = {c.entity_id: c.active for c in plan.commands} if plan is not None else {}
        aux = room.get("room_hvac_mode") if room.get("room_hvac_mode") in ("dry", "fan_only") else None
        if force_off or (window_open and not (aux == "fan_only" and room.get("keep_fan_only_on_window_open", True))):
            aux = None  # A window or a forced stop pauses it, as the auxiliary mode itself does
        chain: list[dict] = []
        for device in devices:
            eid = device["entity_id"]
            is_ac = is_ac_type(device)
            if requested_mode == MODE_HEATING:
                requested = "heat" if plan_active.get(eid, plan is None) else "idle"
            elif requested_mode == MODE_COOLING:
                requested = "cool" if is_ac else "idle"
            else:
                requested = aux if is_ac and aux else "idle"
            wait = None
            if is_held(eid):
                wait = "device_hold"
            elif requested in ("heat", "cool"):
                wait = next((code for code, eids in waits if eid in eids), None)
            if wait is None and eid in parked:
                wait = "strategy_parked"
            state = self.hass.states.get(eid)
            reported = None
            delivering: bool | None = None
            if state is not None and state.state not in ("unavailable", "unknown"):
                action = state.attributes.get("hvac_action")
                reported = {
                    "state": state.state,
                    "hvac_action": action,
                    "setpoint": state.attributes.get("temperature"),
                }
                if action is not None:
                    # What the device does, whatever RoomMind asked: a held AC that still heats runs
                    delivering = action in ("heating", "cooling", "drying") or (
                        action == "fan" and state.state == "fan_only"
                    )
                elif state.state == "off":
                    delivering = False
                elif is_ac and eid in powers:
                    # Hisense reports no hvac_action: the same power rule as the swing policy
                    delivering = powers[eid] >= HEAD_OFFSET_RUNNING_W
            entry: dict[str, Any] = {
                "entity_id": eid,
                "type": "ac" if is_ac else "thermostat",
                "requested": requested,
                "wait": wait,
                "sent": last_sent(eid),
                "reported": reported,
                "delivering": delivering,
            }
            if not is_ac:
                # The opening RoomMind holds (command) and whether the boiler counts it open (confirmation)
                opening = held_opening(eid)
                entry["opening"] = None if opening is None else round(opening * 100)
                entry["boiler_valve"] = self._boiler_manager.valve_status.get(eid)
                if eid in self.support_valves:
                    entry["boiler_support"] = True
            if wait == "boiler_waiting":
                boiler = self._boiler_manager.diagnostics()
                entry["wait_detail"] = boiler["wait_reason"]
                entry["retry_in_seconds"] = boiler["retry_in_seconds"]
            chain.append(entry)
        return chain

    def _build_room_state_dict(
        self,
        *,
        area_id: str,
        room: dict,
        settings: dict,
        current_temp: float | None,
        current_temp_raw: float | None,
        current_humidity: float | None,
        target_temp: float | None,
        targets: TargetTemps,
        display_mode: str,
        display_pf: float,
        heat_source_plan: HeatSourcePlan | None,
        device_max_temp: float | None,
        ac_device_max_temp: float | None,
        device_min_temp: float | None,
        has_external_sensor: bool,
        window_open: bool,
        presence_away: bool,
        force_off: bool,
        mode: str,
        power_fraction: float,
        mold_risk_level: str | None,
        mold_surface_rh: float | None,
        mold_prevention_active_room: bool,
        mold_prevention_strategy: str | None,
        shading_factor: float | None,
        q_occupancy: float,
        cover_eids: list[str],
        cover_result: CoverResult,
        mpc_active: bool,
        compressor_protection_reason: str | None = None,
    ) -> dict:
        """Build the final room state dictionary."""
        _room_devices = room.get("devices", [])
        _direct_eids = get_direct_setpoint_eids(_room_devices)
        # Directness is evaluated only over the devices actually driven in the
        # current mode: cooling only ever commands ACs (TRVs are turned off),
        # heating can command both. Including mode-irrelevant devices in the
        # check previously made a room with a direct AC + a proportional TRV
        # display the TRV's proportional boost value for the AC too, even
        # though async_apply() (see mpc_controller) already sends the correct
        # direct target to the AC. (#device_setpoint mixed-mode display bug)
        _mode_relevant_eids: set[str] = (
            set(get_ac_eids(_room_devices)) if mode == MODE_COOLING else set(get_all_entity_ids(_room_devices))
        )
        _all_direct = bool(_mode_relevant_eids) and _mode_relevant_eids <= _direct_eids
        _ac_shift = self._ac_display_shift(room, settings, mode)
        _active_ac_shifts = (
            {
                c.entity_id: self._head_offsets.offset(c.entity_id, "heat" if mode == MODE_HEATING else "cool")
                for c in heat_source_plan.commands
                if c.device_type == "ac"
            }
            if heat_source_plan is not None
            and settings.get("ac_head_offset_enabled", False)
            and mode in (MODE_HEATING, MODE_COOLING)
            else {}
        )

        return {
            "area_id": area_id,
            "current_temp": current_temp,
            "current_temp_raw": current_temp_raw,
            "current_humidity": current_humidity,
            "target_temp": target_temp,
            "heat_target": targets.heat,
            "cool_target": targets.cool,
            "mode": display_mode,
            "commanded_mode": mode,
            "heating_power": round(display_pf * 100) if display_mode != MODE_IDLE else 0,
            "device_setpoint": self._compute_device_setpoint_orchestrated(
                heat_source_plan,
                current_temp,
                target_temp,
                device_max_temp,
                ac_device_max_temp,
                direct_eids=_direct_eids,
                ac_delta=ac_boost_delta(settings),
                ac_shifts=_active_ac_shifts,
            )
            if heat_source_plan is not None
            else self._compute_device_setpoint(
                mode,
                power_fraction,
                current_temp,
                target_temp,
                has_external_sensor,
                device_max_temp=device_max_temp,
                device_min_temp=device_min_temp,
                has_thermostats=bool(get_trv_eids(_room_devices)),
                has_acs=bool(get_ac_eids(_room_devices)),
                all_direct=_all_direct,
                ac_delta=ac_boost_delta(settings),
                ac_shift=_ac_shift if has_external_sensor else 0.0,
            ),
            "window_open": window_open,
            **build_override_live(
                room,
                suppressed=is_override_suppressed(room, settings, presence_away),
            ),
            "active_schedule_index": self._get_active_schedule_index(room),
            "confidence": self._model_manager.get_confidence(area_id),
            "mpc_active": mpc_active,
            "presence_away": presence_away,
            "force_off": force_off,
            "mold_risk_level": mold_risk_level,
            "mold_surface_rh": (round(mold_surface_rh, 1) if mold_surface_rh is not None else None),
            "mold_prevention_active": mold_prevention_active_room,
            "mold_prevention_strategy": mold_prevention_strategy,
            "shading_factor": shading_factor,
            "q_occupancy": q_occupancy,
            "n_observations": self._model_manager.get_n_observations(area_id),
            "blind_position": (self._cover_orchestrator.get_current_position(area_id) if cover_eids else None),
            "cover_auto_paused": (self._cover_orchestrator.is_user_override_active(area_id) if cover_eids else False),
            "cover_override_until": (self._cover_orchestrator.get_user_override_until(area_id) if cover_eids else None),
            "cover_reason": (cover_result.decision.reason if cover_eids else ""),
            "cover_forced_reason": (cover_result.forced_reason if cover_eids else ""),
            "active_cover_schedule_index": (cover_result.active_cover_schedule_index if cover_eids else -1),
            "active_heat_sources": self._heat_source_states.get(area_id),
            "heat_source": self._heat_source_states.get(area_id, "inactive"),
            "heat_source_reason": heat_source_plan.reason if heat_source_plan else "inactive",
            "heat_source_choice": self._heat_source_choices.get(area_id, "auto"),
            "heat_source_strategy": self._heat_source_strategies.get(area_id, "auto"),
            "heat_source_strategy_configured": configured_strategy(room),
            "heat_source_response": self._heat_source_response(area_id, room),
            "compressor_protection_active": compressor_protection_reason is not None,
            "compressor_protection_reason": compressor_protection_reason,
        }

    @staticmethod
    def _compute_device_setpoint_orchestrated(
        heat_source_plan: HeatSourcePlan,
        current_temp: float | None,
        target_temp: float | None,
        device_max_temp: float | None,
        ac_device_max_temp: float | None,
        direct_eids: set[str] | None = None,
        ac_delta: float | None = None,
        ac_shifts: dict[str, float] | None = None,
    ) -> float | None:
        """Compute device setpoint from the orchestrated heat source plan.

        *ac_shifts*: learned head offset per AC (#461); the shown command's own one applies.
        """
        if current_temp is None or target_temp is None:
            return None
        # Find the most representative active command
        active_cmds = [c for c in heat_source_plan.commands if c.active]
        if not active_cmds:
            return None
        # Pick the first active command (primary preferred, then secondary)
        cmd = active_cmds[0]
        if direct_eids and cmd.entity_id in direct_eids:
            return target_temp
        if cmd.device_type == "thermostat":
            boost = device_max_temp if device_max_temp is not None else HEATING_BOOST_TARGET
        else:
            boost = ac_device_max_temp if ac_device_max_temp is not None else AC_HEATING_BOOST_TARGET
        sp = round(current_temp + cmd.power_fraction * (boost - current_temp), 1)
        sp = max(target_temp, sp)
        sp = min(boost, sp)
        if cmd.device_type != "thermostat" and ac_delta is not None:
            sp = min(sp, target_temp + ac_delta)  # same cap as the controller
        shift = (ac_shifts or {}).get(cmd.entity_id, 0.0) if cmd.device_type != "thermostat" else 0.0
        if shift:
            sp = min(boost, sp + shift)  # the shown AC's learned head offset, as the controller
        return sp

    @staticmethod
    def _compute_device_setpoint(
        mode: str,
        power_fraction: float,
        current_temp: float | None,
        target_temp: float | None,
        has_external_sensor: bool,
        device_max_temp: float | None = None,
        device_min_temp: float | None = None,
        has_thermostats: bool = True,
        has_acs: bool = False,
        all_direct: bool = False,
        ac_delta: float | None = None,
        ac_shift: float = 0.0,
    ) -> float | None:
        """Compute the device setpoint for UI display (Full Control only)."""
        if not has_external_sensor or current_temp is None or target_temp is None:
            return None
        if all_direct:
            return target_temp

        if mode == MODE_HEATING:
            default_boost = HEATING_BOOST_TARGET if has_thermostats else AC_HEATING_BOOST_TARGET
            boost = device_max_temp if device_max_temp is not None else default_boost
            if not has_thermostats and not has_acs:
                return None
            sp = round(current_temp + power_fraction * (boost - current_temp), 1)
            sp = max(target_temp, sp)
            sp = min(boost, sp)
            if not has_thermostats and ac_delta is not None:
                sp = min(sp, target_temp + ac_delta)  # same cap as the controller
            if not has_thermostats and ac_shift:
                sp = min(boost, sp + ac_shift)  # learned head offset, as the controller
            return sp

        if mode == MODE_COOLING and has_acs:
            boost = device_min_temp if device_min_temp is not None else AC_COOLING_BOOST_TARGET
            sp = round(current_temp - power_fraction * (current_temp - boost), 1)
            sp = max(boost, sp)
            sp = min(target_temp, sp)
            if ac_delta is not None:
                sp = max(sp, target_temp - ac_delta)  # same cap as the controller
            if ac_shift:
                sp = max(boost, sp + ac_shift)  # learned head offset, as the controller
            return sp

        return None

    def _read_device_temp(self, room: dict) -> float | None:
        """Read current_temperature from the first thermostat or AC entity."""
        for entity_id in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(entity_id)
            if state and state.attributes.get("current_temperature") is not None:
                try:
                    value = float(state.attributes["current_temperature"])
                except (ValueError, TypeError, OverflowError):
                    continue
                if math.isfinite(value):
                    return value
        return None

    def _observe_device_action(self, room: dict) -> tuple[str | None, float]:
        """Observe actual hvac_action from climate devices for model training.

        When climate control is disabled, devices may still self-regulate.
        This method reads the actual device state so the EKF receives
        correct mode information instead of blindly assuming idle.

        Returns (observed_mode, power_fraction):
          - ("heating", 1.0) / ("cooling", 1.0) / ("idle", 0.0) when conclusive
          - (None, 0.0) when state is unobservable (caller should skip training)
        """
        dominated: str | None = None

        for eid in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown"):
                continue

            # Device explicitly off → conclusively idle
            if state.state == "off":
                if dominated is None:
                    dominated = "idle"
                continue

            # Device in an active hvac_mode → need hvac_action to determine firing
            action = state.attributes.get("hvac_action")
            if action is None:
                # No hvac_action attribute → can't tell if firing → unobservable
                return (None, 0.0)

            if action in ("heating", "preheating"):
                if dominated == "cooling":
                    return (None, 0.0)  # conflicting → skip
                dominated = "heating"
            elif action == "cooling":
                if dominated == "heating":
                    return (None, 0.0)  # conflicting → skip
                dominated = "cooling"
            elif action in ("idle", "off"):
                if dominated is None:
                    dominated = "idle"
            else:
                # drying, fan, etc. — unknown thermal effect → skip
                return (None, 0.0)

        if dominated is None:
            return (None, 0.0)  # no devices or all unavailable

        pf = 1.0 if dominated in ("heating", "cooling") else 0.0
        return (dominated, pf)

    def _afterglow_inputs(
        self,
        area_id: str,
        room: dict,
        system_type: str,
        has_external_sensor: bool,
        current_temp: float | None,
        q_residual: float,
    ) -> tuple[dict[str, Any] | None, float]:
        """(afterglow control inputs or None, q_residual for the controller) of a room (#493).

        Only a radiator room in Full Control with the room switch on and at least one learned
        sample; otherwise None and today's q_residual, so the controller plans as before.
        """
        if not (
            room.get("residual_control_enabled", False)
            and system_type == HEATING_SYSTEM_RADIATOR
            and has_external_sensor
            and self._model_manager.get_residual_samples(area_id) >= 1
        ):
            self._afterglow_reading.remove_room(area_id)
            return None, q_residual
        scale = self._model_manager.get_residual_scale(area_id)
        tau = self._model_manager.get_residual_tau(area_id)
        previous_mode = self._previous_modes.get(area_id, MODE_IDLE)
        planning_temp = None
        if current_temp is not None:
            self._afterglow_reading.observe(area_id, current_temp)
            if previous_mode != MODE_HEATING:
                planning_temp = self._afterglow_reading.estimate(area_id, current_temp)
        inputs = {
            "scale": scale,
            "tau": tau,
            # The run in progress at the radiators' delivered power (a pinned valve's opening)
            "heat_run": self._residual_learner.run_state(area_id) if previous_mode == MODE_HEATING else None,
            "planning_temp": planning_temp,
        }
        return inputs, self._residual_tracker.get_q_residual(area_id, system_type, previous_mode, scale, tau)

    def _head_offset_state(self, state: Any, power_w: float | None, room_mode: str) -> str | None:
        """heat / cool / idle of an AC for the head-offset tracker, None without a usable signal.

        Upstream reads hvac_action only. Units that report none (Hisense ConnectLife) tell
        through their power sensor whether the compressor runs; heat or cool then comes from
        their mode (auto / heat_cool: the mode RoomMind runs the room in).
        """
        if state is None or state.state not in ("heat", "cool", "heat_cool", "auto"):
            return None
        action = state.attributes.get("hvac_action")
        if action is not None:
            return {"heating": "heat", "preheating": "heat", "cooling": "cool", "idle": "idle"}.get(action)
        if power_w is None:
            return None
        if power_w < HEAD_OFFSET_RUNNING_W:
            return "idle"
        if state.state in ("heat", "cool"):
            return str(state.state)
        return {MODE_HEATING: "heat", MODE_COOLING: "cool"}.get(room_mode)

    def _update_head_offset_recovery(
        self, room: dict, heating_acs: set[str], room_temp: float | None, target: float | None
    ) -> None:
        """Detect thermostat stalls without changing the HVAC mode. A higher offset needs the power budget."""
        _, _, powers = self._energy_manager.read_power_breakdown(room) if heating_acs else (0.0, 0, {})
        direct = get_direct_setpoint_eids(room.get("devices", []))
        report = self._energy_manager.read_room_report(room) if heating_acs else None
        room_age = max(0.0, time.time() - report[0]) if report is not None else None

        def admit_restart() -> bool:
            """Check the power of a compressor that the next setpoint may restart; taken when it is sent."""
            area_id = room["area_id"]
            nominal_w = float(room.get("heat_pump_power_watts", 0) or 0)
            watts = self._ac_start_budget_w(area_id, "heating", nominal_w)
            granted = self._power_budget_manager.request_heat_pump(area_id, watts, True, restart=True)
            if granted:
                self._restart_intents[current] = (area_id, checkpoint)
            return granted

        for eid in get_ac_eids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            eligible = eid in heating_acs and eid not in direct and state is not None and state.state == "heat"
            head_temp = head_setpoint = None
            idle = False
            if eligible and state is not None:
                try:
                    head_temp = ha_temp_to_celsius(self.hass, float(state.attributes["current_temperature"]))
                    head_setpoint = ha_temp_to_celsius(self.hass, float(state.attributes["temperature"]))
                except (KeyError, TypeError, ValueError):
                    eligible = False
                action = state.attributes.get("hvac_action")
                # Defrost and unknown power are not evidence of thermostat idle.
                eligible = eligible and (action in ("heating", "idle") or (action is None and eid in powers))
                idle = self._head_offset_state(state, powers.get(eid), MODE_HEATING) == "idle"
            current, checkpoint = eid, self._head_offsets.checkpoint(eid)
            self._head_offsets.update_heating_recovery(
                eid,
                eligible=eligible,
                idle=idle,
                room_temp=room_temp,
                target=target,
                head_temp=head_temp,
                head_setpoint=head_setpoint,
                now=time.monotonic(),
                room_age=room_age,
                admit=admit_restart,
            )

    def _observe_head_offsets(self, room: dict, room_temp: float | None, room_mode: str) -> None:
        """Feed each AC's own reading against the room sensor to the head-offset tracker (#461)."""
        acs = get_ac_eids(room.get("devices", []))
        if not acs:
            return
        _, _, power = self._energy_manager.read_power_breakdown(room)
        now = time.time()
        for eid in acs:
            state = self.hass.states.get(eid)
            device_temp = None
            if state is not None and state.state not in ("unavailable", "unknown"):
                raw = state.attributes.get("current_temperature")
                try:
                    device_temp = ha_temp_to_celsius(self.hass, float(raw)) if raw is not None else None
                except (TypeError, ValueError):
                    device_temp = None
            observed = None if is_held(eid) else self._head_offset_state(state, power.get(eid), room_mode)
            self._head_offsets.observe(eid, observed, device_temp, room_temp, now)

    def _ac_display_shift(self, room: dict, settings: dict, mode: str) -> float:
        """Head offset in the shown device setpoint without orchestration (one value for the room).

        The ACs then get one shared setpoint each shifted by its own offset; the room shows a
        single value, so it carries the offset only when all proportional ACs agree on it.
        """
        if not settings.get("ac_head_offset_enabled", False) or mode not in (MODE_HEATING, MODE_COOLING):
            return 0.0
        devices = room.get("devices", [])
        direct = get_direct_setpoint_eids(devices)
        intent = "heat" if mode == MODE_HEATING else "cool"
        shifts = {self._head_offsets.offset(eid, intent) for eid in get_ac_eids(devices) if eid not in direct}
        return shifts.pop() if len(shifts) == 1 else 0.0

    def _step_residual_learner(
        self,
        *,
        area_id: str,
        room: dict,
        settings: dict,
        mode: str,
        power_fraction: float,
        current_temp_raw: float | None,
        window_open: bool,
        raw_open: bool,
        shading_factor: float | None,
        q_occupancy: float,
        has_external_sensor: bool,
        heat_source_plan: Any | None,
        climate_active: bool,
        boiler_wait: bool,
        compressor_forced_on: bool,
    ) -> None:
        """Feed one cycle to the afterglow learner of a radiator room (learning only, #493)."""
        if room.get("heating_system_type", "") != HEATING_SYSTEM_RADIATOR:
            return
        if area_id not in self._model_manager._estimators:
            # Only a room the EKF already learns: get_model() would create (and persist) a
            # default estimator for a room that never trains (no sensor, learning disabled)
            self._residual_learner.remove_room(area_id)
            self._afterglow_reading.remove_room(area_id)
            return
        devices = room.get("devices", [])
        bypass = bypass_entities(settings)
        room_trvs = set(get_trv_eids(devices))
        plan_cmds = heat_source_plan.commands if heat_source_plan is not None and heat_source_plan.commands else []

        def _on(eid: str) -> bool:
            state = self.hass.states.get(eid)
            return state is not None and state.state not in ("unavailable", "unknown", "off")

        # Delivered power of the room's own radiators only (a pinned valve counts its opening)
        delivered: float | None = None
        if mode == MODE_HEATING and not boiler_wait:
            radiators = room_trvs - bypass
            if plan_cmds:
                radiators &= {c.entity_id for c in plan_cmds if c.active}
            driven = {eid for eid in radiators if _on(eid)}
            if driven:
                delivered = self._delivered_training_power(
                    room, MODE_HEATING, power_fraction, heat_source_plan, entity_ids=driven
                )

        # An AC disturbs only while it heats: its hvac_action when it reports one, else its
        # mode or the plan (the Hisense units report no hvac_action)
        plan_acs = {c.entity_id for c in plan_cmds if c.active and c.device_type == "ac"}
        ac_heating = compressor_forced_on
        for eid in get_ac_eids(devices):
            state = self.hass.states.get(eid)
            if state is None:
                continue
            action = state.attributes.get("hvac_action")
            if action is not None:
                ac_heating = ac_heating or action in ("heating", "preheating")
            else:
                ac_heating = (
                    ac_heating or state.state in ("heat", "heat_cool") or (mode == MODE_HEATING and eid in plan_acs)
                )
        # The boiler manager opens a bypass radiator on its own; its heat is not modelled
        bypass_heating = bool(room_trvs & bypass) and self._boiler_manager.heat_available
        valve_open_idle = mode != MODE_HEATING and any(
            (held_opening(eid) or 0.0) > 0.0 for eid in get_valve_entities(devices)
        )
        system_type = room.get("heating_system_type", "")
        learned_tau = self._model_manager.get_residual_tau(area_id)
        sample = self._residual_learner.step(
            area_id,
            model=self._model_manager.get_model(area_id),
            system_type=system_type,
            mode=mode,
            delivered_power=delivered,
            current_temp=current_temp_raw,
            T_outdoor=self.outdoor_temp_effective,
            dt_minutes=UPDATE_INTERVAL / 60.0,
            q_solar=self._current_q_solar * (shading_factor if shading_factor is not None else 1.0),
            q_occupancy=q_occupancy,
            disturbed=(
                window_open
                or raw_open
                or not climate_active
                or not has_external_sensor
                or bool(room.get("is_outdoor", False))
                or boiler_wait
                or ac_heating
                or bypass_heating
                or valve_open_idle
            ),
            tau_minutes=learned_tau,
            # Paused model learning: the run bookkeeping afterglow control reads goes on
            learning=area_id not in settings.get("learning_disabled_rooms", []),
        )
        if sample is None:
            return
        # The scale sample is measured against the current decay time; a new decay time then
        # rescales it so the learned total heat stays (update_residual_tau)
        self._model_manager.update_residual_scale(area_id, sample)
        tau_sample = self._residual_learner.take_tau_sample(area_id)
        if tau_sample is not None:
            self._model_manager.update_residual_tau(area_id, tau_sample, residual_tau(system_type))
        _LOGGER.debug(
            "Room '%s': residual heat sample %.2f (decay %s min), learned scale %.2f, decay %.1f min",
            area_id,
            sample,
            tau_sample,
            self._model_manager.get_residual_scale(area_id),
            residual_tau(system_type, self._model_manager.get_residual_tau(area_id)),
        )

    def _delivered_training_power(
        self,
        room: dict,
        mode: str,
        commanded_pf: float,
        heat_source_plan: Any | None,
        entity_ids: set[str] | None = None,
        *,
        nothing_driven: float | None = None,
    ) -> float:
        """Share of the driven devices that report running in ``mode`` (EKF training label).

        Driven devices: the plan's active commands with orchestration, else every device
        that is not off. A parked device still running (compressor hold) delivers, so it
        counts as well. Devices without a usable ``hvac_action`` keep their commanded pf;
        no observable device at all keeps ``commanded_pf``. ``entity_ids`` limits the driven
        and parked devices to these (the afterglow learner's radiators). ``nothing_driven``
        replaces ``commanded_pf`` when none of them is driven or observed (a source that is off).
        """
        running_actions = ("heating", "preheating") if mode == MODE_HEATING else ("cooling",)
        if heat_source_plan is not None and heat_source_plan.commands:
            driven = {c.entity_id: c.power_fraction for c in heat_source_plan.commands if c.active}
            parked = [c.entity_id for c in heat_source_plan.commands if not c.active]
        else:
            driven = dict.fromkeys(get_all_entity_ids(room.get("devices", [])), commanded_pf)
            parked = []
        if entity_ids is not None:
            driven = {eid: pf for eid, pf in driven.items() if eid in entity_ids}
            parked = [eid for eid in parked if eid in entity_ids]
        valve_eids = get_valve_entities(room.get("devices", []))
        ac_eids = set(get_ac_eids(room.get("devices", [])))
        _, _, ac_powers = self._energy_manager.read_power_breakdown(room) if ac_eids else (0.0, 0, {})
        labels: list[float] = []
        for eid, pf in driven.items():
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown", "off"):
                continue
            action = state.attributes.get("hvac_action")
            if eid in valve_eids and mode == MODE_HEATING:
                # The valve sits at the opening RoomMind holds; its hvac_action says only that it is open
                held = held_opening(eid)
                # Opened for the start, no hot water yet: the boiler's floor is no heat
                if self._boiler_manager.state == BoilerState.PREOPENING:
                    held = None
                labels.append(held if held is not None else pf)
            elif action in running_actions:
                labels.append(1.0)
            elif action in ("idle", "off", "heating", "preheating", "cooling"):
                labels.append(0.0)
            elif action is None and eid in ac_eids and eid in ac_powers:
                observed = self._head_offset_state(state, ac_powers[eid], mode)
                labels.append(0.0 if observed == "idle" else pf)
            else:
                labels.append(pf)
        for eid in parked:
            state = self.hass.states.get(eid)
            if state is not None and state.attributes.get("hvac_action") in running_actions:
                labels.append(1.0)
        if labels:
            return sum(labels) / len(labels)
        return commanded_pf if nothing_driven is None else nothing_driven

    def _source_hint(self, room: dict, area_id: str) -> str | None:
        """The sources the room's last plan heated with; None outside rooms with both."""
        devices = room.get("devices", [])
        if not get_trv_eids(devices) or not get_ac_eids(devices):
            return None
        return _SOURCE_HINTS.get(self._heat_source_states.get(area_id) or "")

    def _source_training_fractions(
        self, room: dict, ekf_mode: str | None, ekf_pf: float, heat_source_plan: Any | None
    ) -> tuple[float, float] | None:
        """Delivered (radiators, AC) output for the per-source rates (P1); None without both.

        Only a batch the EKF learns as heating has any: every other one is (0, 0) and makes
        the per-source learner start its settle time over.
        """
        devices = room.get("devices", [])
        trvs, acs = set(get_trv_eids(devices)), set(get_ac_eids(devices))
        if not trvs or not acs:
            return None
        if ekf_mode != MODE_HEATING:
            return (0.0, 0.0)
        return (
            self._delivered_training_power(room, MODE_HEATING, ekf_pf, heat_source_plan, trvs, nothing_driven=0.0),
            self._delivered_training_power(room, MODE_HEATING, ekf_pf, heat_source_plan, acs, nothing_driven=0.0),
        )

    def _devices_lack_hvac_action(self, room: dict) -> bool:
        """Return True if at least one active device lacks hvac_action.

        Used to distinguish 'missing attribute' from other reasons
        _observe_device_action returns None (conflicts, unavailable, etc.).
        """
        for eid in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown", "off"):
                continue
            if state.attributes.get("hvac_action") is None:
                return True
        return False

    def _infer_device_mode(self, room: dict) -> str:
        """Infer heating/cooling from hvac_mode when hvac_action is unavailable.

        Compares current_temperature to the device setpoint to avoid showing
        'Heating' when the thermostat is in heat mode but already at target.
        Used for display and as a fallback for EKF training when hvac_action
        is missing (Managed Mode and learn-only mode).  See #69, #332.

        Handles single-setpoint modes ('heat', 'cool') and range modes
        ('heat_cool', 'auto') — the latter via ``target_temp_low`` /
        ``target_temp_high``.  A range mode without explicit low/high
        setpoints is ambiguous, so it stays idle (conservative, see #332).
        """
        for eid in get_all_entity_ids(room.get("devices", [])):
            state = self.hass.states.get(eid)
            if state is None or state.state in ("unavailable", "unknown", "off"):
                continue
            current = state.attributes.get("current_temperature")
            setpoint = state.attributes.get("temperature")
            if state.state == "heat":
                if current is not None and setpoint is not None and current >= setpoint:
                    continue  # at or above setpoint — not actively heating
                return MODE_HEATING
            if state.state == "cool":
                if current is not None and setpoint is not None and current <= setpoint:
                    continue  # at or below setpoint — not actively cooling
                return MODE_COOLING
            if state.state in ("heat_cool", "auto"):
                # Range mode: the device fires only once the room temp leaves
                # the [low, high] dead-band.  Above high → cooling, below low →
                # heating, within the band (or setpoints missing) → idle.
                low = state.attributes.get("target_temp_low")
                high = state.attributes.get("target_temp_high")
                if current is not None and high is not None and current > high:
                    return MODE_COOLING
                if current is not None and low is not None and current < low:
                    return MODE_HEATING
                continue
        return MODE_IDLE

    def _evaluate_air_quality(self, area_id: str, room: dict) -> dict[str, Any]:
        """CO2/VOC readings and whether the air is bad, with hysteresis (#267).

        Judged whatever climate control does: the binary sensor and the hint are a measurement,
        like the mold risk. Without a VOC threshold the VOC reading is shown, not judged.
        """
        now = time.time()
        result = dict(_NO_AIR_QUALITY)
        bad: list[str] = []
        # A run RoomMind started before a restart or reload: its air was bad then
        venting = self._ventilation.is_running(room.get("ventilation_entity") or "")
        for kind, threshold in (
            ("co2", room.get("co2_threshold") or DEFAULT_CO2_THRESHOLD),
            ("voc", room.get("voc_threshold")),
        ):
            sensor = room.get(f"{kind}_sensor")
            if not sensor:
                continue
            value = read_sensor_value(self.hass, sensor, area_id, kind.upper())
            result[kind] = value
            if self._air_quality.evaluate(area_id, kind, value, threshold, now, assume_bad=venting):
                bad.append(kind)
        result["air_quality_bad"] = bool(bad)
        result["air_quality_reason"] = bad[0] if bad else None
        return result

    async def _async_reconcile_ventilation(self, room_states: dict[str, dict]) -> None:
        """Run each room's ventilation entity while its air is bad (#267).

        Against the live store: a room deleted or an entity removed during the cycle no longer
        claims its unit, which then goes off if RoomMind switched it on. Rooms under climate
        control off claim nothing either (nothing switched on; a unit RoomMind runs goes off
        once). One entity in several rooms runs while any of them needs it.
        """
        store = self.hass.data[DOMAIN]["store"]
        rooms = rooms_with_area(self.hass, store.get_rooms())
        wanted: dict[str, bool] = {}
        # Live, not the cycle's snapshot: the global switch may have gone off while rooms ran
        if store.get_settings().get("climate_control_active", True):
            for area_id, room in rooms.items():
                entity_id = room.get("ventilation_entity")
                if not entity_id or not has_air_quality_sensor(room) or not room.get("climate_control_enabled", True):
                    continue
                bad = bool((room_states.get(area_id) or {}).get("air_quality_bad"))
                wanted[entity_id] = wanted.get(entity_id, False) or bad
        try:
            await self._ventilation.async_reconcile(wanted, time.time())
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Ventilation control failed", exc_info=True)
        for area_id, rs in room_states.items():
            entity_id = (rooms.get(area_id) or {}).get("ventilation_entity")
            rs["air_ventilation_active"] = bool(entity_id and self._ventilation.is_running(entity_id))
        if self._ventilation.dirty:
            await self.hass.data[DOMAIN]["store"].async_save_settings(
                {"ventilation_state": self._ventilation.get_state()}
            )
            self._ventilation.dirty = False

    def note_room_deleted(self, area_id: str, room: dict) -> bool:
        """Remember a room deleted in the panel, so the next cycle switches its devices off.

        Returns False when RoomMind did not drive them (room control off, outdoor area):
        then nothing is sent. Not now: a cycle running at the same time could still send
        the room's last command after it.
        """
        # A cycle that already took this room's snapshot must not apply it any more
        self._manual_command_generations[area_id] = self._manual_command_generations.get(area_id, 0) + 1
        # Its valve-protection cycles end without a command, whatever happens next: with
        # control off a device run by hand must not be touched by a cycle's end either.
        others = {
            e
            for other_id, other in self.hass.data[DOMAIN]["store"].get_rooms().items()
            if other_id != area_id
            for e in get_all_entity_ids(other.get("devices", []))
        }
        for eid in get_all_entity_ids(room.get("devices", [])):
            if eid not in others:
                self._valve_manager.forget_cycle(eid)
        # A resting room whose shutdown is complete: everything was sent already
        if room.get(REST_SWITCHED_OFF):
            return False
        if room.get("is_outdoor") or not room.get("climate_control_enabled", True):
            return False
        if not self._live_climate_control_active():
            return False
        self._pending_shutdowns.queue(area_id, list(room.get("devices", [])), time.time())
        return True

    async def async_save_pending_shutdowns(self) -> None:
        """Persist the pending shutdown list when it changed (it must survive a restart)."""
        if self._pending_shutdowns.dirty:
            self._pending_shutdowns.dirty = False
            await self.hass.data[DOMAIN]["store"].async_save_settings(
                {"pending_shutdowns": self._pending_shutdowns.to_dict()}
            )

    def _room_still_runs(self, area_id: str) -> bool:
        """Live check after an await: the room is still stored and its area still exists."""
        return self.hass.data[DOMAIN]["store"].get_room(area_id) is not None and has_area(self.hass, area_id)

    def _live_climate_control_active(self) -> bool:
        """Global climate control as stored now (not a cycle's copy of the settings)."""
        return bool(self.hass.data[DOMAIN]["store"].get_settings().get("climate_control_active", True))

    def _running_devices(self) -> set[str]:
        """Devices a running room (stored, with area) drives, live."""
        rooms = rooms_with_area(self.hass, self.hass.data[DOMAIN]["store"].get_rooms())
        return {e for room in rooms.values() for e in get_all_entity_ids(room.get("devices", []))}

    async def _async_process_pending_shutdowns(self) -> None:
        """Switch off the devices of deleted and resting rooms (#494, W1.6); store-backed.

        Global climate control off drops a deleted room's work unsent (a device someone runs
        by hand while RoomMind is off must stay on); a resting room waits for control to come
        back. A device a running room drives, or a boiler bypass TRV, is left to its owner.
        Checked against the live store before each command, under the waiting room's command
        lock. An unavailable device gets no command until it is back or its entry expires.
        """
        store = self.hass.data[DOMAIN]["store"]
        pending = self._pending_shutdowns
        now = time.time()
        stored = store.get_rooms()
        if not self._live_climate_control_active():
            for area_id in {a for _, e in pending.open_entries() for a in e["areas"]} - set(stored):
                pending.forget_area(area_id)
            await self.async_save_pending_shutdowns()
            return
        for area_id, room in stored.items():
            if has_area(self.hass, area_id):
                # Running again (area back, also without an event, e.g. during setup): no longer
                # waiting, and its entities come back as a resume would bring them
                if room.get(REST_SWITCHED_OFF):
                    resumed = await store.async_update_room(
                        area_id, {REST_SWITCHED_OFF: False, REST_SHUTDOWN_EXPIRED: False}
                    )
                    if area_id not in self._entity_areas and getattr(self, "async_add_entities", None):
                        await self.async_room_added(resumed)
                pending.forget_area(area_id)
            elif not room.get(REST_SWITCHED_OFF) and self._room_rest_shutdown_wanted(room):
                pending.queue(area_id, list(room.get("devices", [])), now)
        for eid, open_entry in pending.open_entries():
            areas = sorted(open_entry["areas"])
            for _attempt in range(5):
                # Serialized with the commands of every room waiting for it (in a fixed order): a
                # cycle holding a lock finishes first, one waiting carries a stale generation.
                async with AsyncExitStack() as locks:
                    for lock_area in areas:
                        await locks.enter_async_context(self._room_command_locks.setdefault(lock_area, asyncio.Lock()))
                    entry = pending.get(eid)
                    if entry is not None and not set(entry["areas"]) <= set(areas):
                        # A room started waiting meanwhile: its lock is needed too
                        areas = sorted(set(areas) | set(entry["areas"]))
                        continue
                    await self._async_shut_pending_device(eid, entry, now)
                break
        stored = store.get_rooms()
        for area_id, room in stored.items():
            if has_area(self.hass, area_id) or room.get(REST_SWITCHED_OFF):
                continue
            if not self._room_rest_shutdown_wanted(room):
                continue
            done, expired = pending.room_done(area_id)
            if done:
                await store.async_update_room(area_id, {REST_SWITCHED_OFF: True, REST_SHUTDOWN_EXPIRED: expired})
        stored = store.get_rooms()
        pending.cleanup({a for a, r in stored.items() if not has_area(self.hass, a) and not r.get(REST_SWITCHED_OFF)})
        await self.async_save_pending_shutdowns()

    async def _async_shut_pending_device(self, eid: str, entry: dict | None, now: float) -> None:
        """Switch one pending device off, its waiting rooms' locks held; records its outcome."""
        store = self.hass.data[DOMAIN]["store"]
        pending = self._pending_shutdowns
        if not self._live_climate_control_active():
            return
        # Re-read after the wait: a resume or another pass may have settled or dropped it
        if entry is None or not entry["areas"] or entry["outcome"] is not None:
            return
        # The boiler manager owns the hydraulic bypass and support TRVs: it opens and releases them
        if eid in self._running_devices() or eid in self._boiler_manager.owned_valves(store.get_settings()):
            pending.resolve(eid, "driven")
            return
        area_id = entry["areas"][0]
        revision = pending.revision(eid)
        state = self.hass.states.get(eid)
        if state is None or state.state not in ("unavailable", "unknown"):
            try:
                await async_turn_off_climate(self.hass, eid, area_id=area_id)
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Room '%s': could not switch '%s' off", area_id, eid, exc_info=True)
            # A valve-protection cycle of it would otherwise command it again when it ends
            self._valve_manager.forget_cycle(eid)
            await self._async_release_valves(area_id, [entry["device"]], hand_back=False)
        if pending.revision(eid) != revision:
            # A room started waiting while the command was out: next pass, with its lock too
            return
        if self._is_switched_off(eid):
            pending.resolve(eid, "off")
        elif pending.expired(eid, now):
            _LOGGER.warning("Room '%s': '%s' did not switch off within a day, giving up", area_id, eid)
            pending.resolve(eid, "expired")

    def _room_rest_shutdown_wanted(self, room: dict) -> bool:
        """A resting room's devices are switched off only where RoomMind drove them."""
        return not room.get("is_outdoor") and room.get("climate_control_enabled", True)

    async def async_room_paused(self, area_id: str) -> None:
        """The room's area was deleted: the room rests (#494).

        Its entities go, its run state is forgotten (learned model and history stay), a
        dehumidifier RoomMind runs is released, and the next cycles switch its devices off.
        """
        store = self.hass.data[DOMAIN]["store"]
        room = store.get_room(area_id)
        if room is None:
            return
        # A cycle that already took this room's snapshot must not apply it any more
        self._manual_command_generations[area_id] = self._manual_command_generations.get(area_id, 0) + 1
        running = self._running_devices()
        for eid in get_all_entity_ids(room.get("devices", [])):
            if eid not in running:
                self._valve_manager.forget_cycle(eid)
        device = room.get("dehumidifier")
        if device:
            async with self._dehumidifier_manager.lock:
                try:
                    await self._dehumidifier_manager.release(
                        device,
                        None,
                        self._live_climate_control_active() and room.get("climate_control_enabled", True),
                        keep_learned=True,
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("Room '%s' rests: could not release its dehumidifier", area_id, exc_info=True)
        self._forget_room(area_id)
        await self.async_request_refresh()

    async def async_room_resumed(self, area_id: str) -> None:
        """The room's area is back: the room runs again with its entities."""
        store = self.hass.data[DOMAIN]["store"]
        room = store.get_room(area_id)
        if room is None:
            return
        if room.get(REST_SWITCHED_OFF) or room.get(REST_SHUTDOWN_EXPIRED):
            room = await store.async_update_room(area_id, {REST_SWITCHED_OFF: False, REST_SHUTDOWN_EXPIRED: False})
        self._pending_shutdowns.forget_area(area_id)
        await self.async_save_pending_shutdowns()
        await self.async_room_added(room)

    async def _async_release_valves(self, area_id: str, devices: list[dict], *, hand_back: bool = True) -> None:
        """Hand every valve RoomMind pins in this room back to its TRV (#413)."""
        for entity_id, valve in get_valve_entities(devices).items():
            try:
                await async_release_valve(
                    self.hass,
                    entity_id,
                    valve.opening,
                    valve.closing,
                    area_id=area_id,
                    hand_back=hand_back,
                    idle_opening=valve.idle_opening,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Room '%s': releasing the valve of '%s' failed", area_id, entity_id, exc_info=True)

    def _is_switched_off(self, eid: str) -> bool:
        """True when a device is off, gone, or has no off mode (heat-only TRVs get min_temp instead)."""
        state = self.hass.states.get(eid)
        if state is None or state.state == "off":
            return True
        modes = state.attributes.get("hvac_modes") or []
        return bool(modes) and "off" not in modes

    def _warn_block_temp_rejected(self, area_id: str, field: str, raw: Any) -> None:
        """Log a rejected schedule block temperature once per distinct value."""
        key = (area_id, field, str(raw))
        if key in self._block_temp_warned:
            return
        self._block_temp_warned.add(key)
        _LOGGER.warning(
            "Room '%s': schedule block %s=%r is outside the plausible range "
            "%.1f-%.1f C and was ignored - falling back to the comfort target. "
            "Check the schedule helper for a typo.",
            area_id,
            field,
            raw,
            MIN_TARGET_TEMP,
            MAX_TARGET_TEMP,
        )

    def _read_window_states(self, room: dict) -> dict[str, str | None]:
        """Return the raw state of each configured window/door sensor (None if it has no state object)."""
        states: dict[str, str | None] = {}
        for entity_id in room.get("window_sensors", []):
            state = self.hass.states.get(entity_id)
            states[entity_id] = state.state if state else None
        return states

    def _window_privacy(self, room: dict) -> tuple[frozenset[str], frozenset[str]]:
        """Window sensors that reveal presence, and those reliably read as not revealing it (diagnostics)."""
        # An occupancy sensor of any room reveals presence, also as another room's window
        occupancy = self._occupancy_sensors | set(room.get("occupancy_sensors") or [])
        private: set[str] = set()
        public: set[str] = set()
        for entity_id in room.get("window_sensors", []):
            state = self.hass.states.get(entity_id)
            if is_private_entity(entity_id, state, occupancy):
                private.add(entity_id)
            elif state is not None and state.state not in ("unavailable", "unknown"):
                public.add(entity_id)
        return frozenset(private), frozenset(public)

    def _is_window_open(self, room: dict) -> bool:
        """Raw contact state (no open/close delays) for the mold DRY protection.

        A sensor that dropped out keeps its last reading for the grace period; one never
        seen since startup counts as open until it reports or the period ends (#437).
        """
        states = self._read_window_states(room)
        return self._window_manager.peek_open(room.get("area_id", "unknown"), states) is not False

    @staticmethod
    def _comfort_block_at(
        schedule_entity_id: str | None, blocks: dict | None, state: Any
    ) -> Callable[[float], bool] | None:
        """Whether a schedule block runs at a time; None for a room without a schedule (always comfort).

        Without readable blocks the schedule's present state stands for every time, and an
        unavailable one counts as running, like in _resolve_schedule_targets.
        """
        from .utils.schedule_utils import find_active_block

        if not schedule_entity_id:
            return None
        if blocks is None:
            running = state is None or state.state in (SCHEDULE_STATE_ON, "unavailable", "unknown")
            return lambda _ts: running
        return lambda ts: find_active_block(blocks, ts) is not None

    @staticmethod
    def _lookahead_resolver(
        base_resolver: Callable[[float], TargetTemps],
        room: dict,
        settings: dict,
        presence_away: bool,
        pets: PetPlan | None = None,
    ) -> Callable[[float], TargetTemps]:
        """MPC lookahead targets following the same pipeline as the live target.

        The planner used to see only override/vacation/presence/schedule: a
        comfort profile overrode even active overrides, manual HEAT/COOL
        targets and the night setback were ignored, so the MPC kept heating to
        the day target while the room displayed its night target.
        """
        profile = active_profile(room)
        requested = room.get("room_hvac_mode")
        logical_heat = float(room.get("logical_heat_target", room.get("comfort_heat", DEFAULT_COMFORT_HEAT)))
        logical_cool = float(room.get("logical_cool_target", room.get("comfort_cool", DEFAULT_COMFORT_COOL)))
        override_until = room.get("override_until")
        has_override = room.get("override_heat") is not None or room.get("override_cool") is not None
        override_suppressed = presence_away and bool(settings.get("presence_clears_override", False))
        vacation_until = settings.get("vacation_until")
        has_vacation_temp = settings.get("vacation_temp") is not None

        def in_pet_targets(plan: PetPlan, vacation_now: bool) -> bool:
            return plan.vacation if vacation_now and has_vacation_temp else presence_away and plan.absence

        def resolver(timestamp: float) -> TargetTemps:
            base = base_resolver(timestamp)
            override_now = (
                has_override and not override_suppressed and (override_until is None or timestamp < override_until)
            )
            vacation_now = vacation_until is not None and timestamp < vacation_until
            if requested in ("heat", "cool"):
                base = TargetTemps(
                    heat=logical_heat if requested == "heat" else None,
                    cool=logical_cool if requested == "cool" else None,
                )
            elif pets is not None and not override_now and in_pet_targets(pets, vacation_now):
                return base  # their night rule is in them already
            elif profile:
                if not (override_now or vacation_now or presence_away):
                    base = TargetTemps(
                        heat=float(profile.get("heat_target", base.heat)) if base.heat is not None else None,
                        cool=float(profile.get("cool_target", base.cool)) if base.cool is not None else None,
                    )
            return apply_night_targets(room, base, dt_util.as_local(dt_util.utc_from_timestamp(timestamp)))[0]

        return resolver

    def _apply_outdoor_gate_hysteresis(self, settings: dict) -> dict:
        """Return settings whose outdoor gate thresholds include hysteresis.

        The configured heating max / cooling min are hard thresholds; an outdoor
        sensor hovering around them switched heating or cooling every cycle.
        The gate state is kept here and expressed as effective thresholds, so
        every consumer (controller, optimizer, master devices) agrees.
        """
        outdoor = self.outdoor_temp_effective
        if outdoor is None:
            return settings
        half = OUTDOOR_GATE_HYSTERESIS / 2
        heat_max = float(settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX))
        cool_min = float(settings.get("outdoor_cooling_min", DEFAULT_OUTDOOR_COOLING_MIN))
        if self._heat_gate_open is None:
            self._heat_gate_open = outdoor <= heat_max
        elif self._heat_gate_open and outdoor > heat_max + half:
            self._heat_gate_open = False
        elif not self._heat_gate_open and outdoor < heat_max - half:
            self._heat_gate_open = True
        if self._cool_gate_open is None:
            self._cool_gate_open = outdoor >= cool_min
        elif self._cool_gate_open and outdoor < cool_min - half:
            self._cool_gate_open = False
        elif not self._cool_gate_open and outdoor > cool_min + half:
            self._cool_gate_open = True
        effective = dict(settings)
        effective["outdoor_heating_max"] = heat_max + half if self._heat_gate_open else heat_max - half
        effective["outdoor_cooling_min"] = cool_min - half if self._cool_gate_open else cool_min + half
        return effective

    def _outdoor_gate_rescue(self, area_id: str, current_temp: float | None, targets: TargetTemps) -> dict[str, bool]:
        """Directions that may ignore the outdoor gate for this room.

        The gate is a season heuristic. A room clearly below its heating target
        (or above its cooling target) is served anyway; once rescued it keeps
        going until the target is reached.
        """
        if current_temp is None:
            return {}
        previous = self._previous_modes.get(area_id, MODE_IDLE)
        rescue: dict[str, bool] = {}
        if targets.heat is not None and (
            current_temp <= targets.heat - OUTDOOR_GATE_RESCUE_DELTA
            or (previous == MODE_HEATING and current_temp < targets.heat)
        ):
            rescue["heat"] = True
        outdoor = self.outdoor_temp_effective
        if (
            targets.cool is not None
            and (outdoor is None or outdoor >= OUTDOOR_COOLING_HARD_MIN)
            and (
                current_temp >= targets.cool + OUTDOOR_GATE_RESCUE_DELTA
                or (previous == MODE_COOLING and current_temp > targets.cool)
            )
        ):
            rescue["cool"] = True
        return rescue

    def _is_presence_away(self, room: dict, settings: dict) -> bool:
        """Return True if presence detection says all relevant persons are away."""
        return self.occupancy.is_away(room, settings)

    def _get_active_schedule_index(self, room: dict) -> int:
        """Return the index of the active schedule in room['schedules'].

        Returns -1 if there are no schedules.
        """

        return resolve_schedule_index(self.hass, room)

    def _resolve_target_temps(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None = None,
        schedule_entity_id: str | None = None,
    ) -> TargetTemps:
        """Resolve dual heat/cool target temperatures (see _resolve_target_temps_and_reason)."""
        return self._resolve_target_temps_and_reason(room, settings, schedule_blocks, schedule_entity_id)[0]

    def _resolve_target_temps_and_reason(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None = None,
        schedule_entity_id: str | None = None,
    ) -> tuple[TargetTemps, str]:
        """Resolve dual heat/cool target temperatures and what set them.

        The reason is a TARGET_REASON_* value, empty for the profile/schedule/comfort/eco;
        it is recorded with the history and the analytics chart marks the target line with it.

        Priority: override > vacation > presence away > schedule block temp > comfort/eco.
        While pets are alone at home their targets replace the ones of vacation and presence away.
        Returns TargetTemps(heat, cool). None values mean "force off".

        When ``presence_clears_override`` is enabled in settings and the room is
        currently presence-away (and not ``ignore_presence``), the override is
        held in the store but skipped here so the room follows the presence-away
        branch instead.
        """
        # 1. Override — split heat/cool dead-band (suppressed when presence-away clears it)
        override_heat = room.get("override_heat")
        override_cool = room.get("override_cool")
        override_until = room.get("override_until")
        if override_heat is not None or override_cool is not None:
            if override_until is None or time.time() < override_until:
                presence_away_now = not room.get("ignore_presence", False) and self._is_presence_away(room, settings)
                if not (presence_away_now and bool(settings.get("presence_clears_override", False))):
                    return TargetTemps(heat=override_heat, cool=override_cool), TARGET_REASON_OVERRIDE
            else:
                # Timed override has expired — auto-clear
                area_id = room.get("area_id", "unknown")
                store = self.hass.data[DOMAIN]["store"]
                self.hass.async_create_task(
                    store.async_update_room(
                        area_id,
                        {
                            "override_heat": None,
                            "override_cool": None,
                            "override_until": None,
                            "override_type": None,
                        },
                    )
                )

        pets = self.occupancy.pet_plan(room, settings)

        def pet_targets(plan: PetPlan) -> TargetTemps:
            in_block = self._in_comfort_block(schedule_blocks, schedule_entity_id)
            return plan.targets(time.time(), in_block)

        # 2. Vacation
        vacation_until = settings.get("vacation_until")
        if vacation_until is not None:
            if time.time() < vacation_until:
                vacation = vacation_targets(room, settings)
                if vacation is not None:
                    if pets is not None and pets.vacation:
                        return pet_targets(pets), TARGET_REASON_PETS
                    return vacation, TARGET_REASON_VACATION
            elif self._vacation_clear_scheduled_for != vacation_until:
                # One save for all rooms, not one per room in the same tick.
                self._vacation_clear_scheduled_for = vacation_until
                self.hass.async_create_task(
                    self.hass.data[DOMAIN]["store"].async_save_settings(
                        {
                            "vacation_until": None,
                        }
                    )
                )

        # 2.5 Presence-based eco or off (skip if room ignores presence)
        if not room.get("ignore_presence", False) and self._is_presence_away(room, settings):
            if pets is not None and pets.absence:
                return pet_targets(pets), TARGET_REASON_PETS
            if settings.get("presence_away_action", "eco") == "off":
                return TargetTemps(heat=None, cool=None), TARGET_REASON_AWAY
            return (
                TargetTemps(
                    heat=room.get("eco_heat", DEFAULT_ECO_HEAT),
                    cool=room.get("eco_cool", DEFAULT_ECO_COOL),
                ),
                TARGET_REASON_AWAY,
            )

        return self._resolve_schedule_targets(room, settings, schedule_blocks, schedule_entity_id), ""

    def _track_vacation_mold(self, area_id: str, settings: dict, surface_rh: float | None) -> None:
        """Follow the estimated wall humidity of a room on vacation; None: nothing to act on."""
        boost = float(settings.get("vacation_mold_boost") or 0)
        if boost <= 0 or surface_rh is None:
            self._vacation_mold.pop(area_id, None)
            return
        now = time.time()
        raised, since = self._vacation_mold.get(area_id, (False, None))
        # Each degree lowers the wall's figure: a higher end would undo the raise and start over
        end = VACATION_MOLD_BOOST_RH - VACATION_MOLD_BOOST_RH_PER_DEGREE * boost - 1.0
        if not (surface_rh < end if raised else surface_rh >= VACATION_MOLD_BOOST_RH):
            since = None
        elif since is None or since > now:
            since = now
        elif now - since >= VACATION_MOLD_BOOST_SECONDS:
            raised, since = not raised, None
        self._vacation_mold[area_id] = (raised, since)

    def vacation_mold_boost(self, area_id: str, settings: dict) -> float:
        """Degrees added to the room's vacation heating against mold, as of its last cycle."""
        raised = self._vacation_mold.get(area_id, (False, None))[0]
        return float(settings.get("vacation_mold_boost") or 0) if raised else 0.0

    def _in_comfort_block(self, schedule_blocks: dict | None, schedule_entity_id: str | None) -> bool:
        """Whether the room's schedule is on now; one without a schedule, or an unreadable one, counts as on."""
        from .utils.schedule_utils import in_comfort_block

        if schedule_blocks is not None or not schedule_entity_id:
            return in_comfort_block(schedule_blocks, time.time())
        state = self.hass.states.get(schedule_entity_id)
        return state is None or state.state != "off"

    def _resolve_schedule_targets(
        self,
        room: dict,
        settings: dict,
        schedule_blocks: dict | None,
        schedule_entity_id: str | None,
    ) -> TargetTemps:
        """Profile / schedule block / comfort / eco targets (step 3 of the target resolution)."""
        from .utils.schedule_utils import find_active_block

        # 3. Schedule / comfort / eco
        profile = active_profile(room)
        if profile:
            return TargetTemps(
                heat=float(profile.get("heat_target", room.get("comfort_heat", DEFAULT_COMFORT_HEAT))),
                cool=float(profile.get("cool_target", room.get("comfort_cool", DEFAULT_COMFORT_COOL))),
            )
        comfort_heat = room.get("comfort_heat", DEFAULT_COMFORT_HEAT)
        comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
        eco_heat = room.get("eco_heat", DEFAULT_ECO_HEAT)
        eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)

        # schedule_entity_id is pre-resolved by the caller (_async_process_room) to avoid
        # a second resolve_schedule_index() call that could diverge if selector state changes.
        if not schedule_entity_id:
            return TargetTemps(heat=comfort_heat, cool=comfort_cool)

        state = self.hass.states.get(schedule_entity_id)
        state_unavailable = state is None or state.state in ("unavailable", "unknown")

        if state_unavailable:
            # #308 follow-up: when the schedule entity briefly flickers to
            # unavailable/unknown, derive on/off from cached blocks instead of
            # jumping to comfort_heat. Without cached blocks we have no signal,
            # so comfort_heat remains the last-resort fallback.
            if schedule_blocks is None:
                return TargetTemps(heat=comfort_heat, cool=comfort_cool)
            if find_active_block(schedule_blocks, time.time()) is None:
                if settings.get("schedule_off_action", "eco") == "off":
                    return TargetTemps(heat=None, cool=None)
                return TargetTemps(heat=eco_heat, cool=eco_cool)
            # Block is active right now: fall through to block resolution below.

        if state_unavailable or state.state == SCHEDULE_STATE_ON:
            if schedule_blocks is not None:
                # Read all temperature fields from block data.
                # HA does not expose custom data keys (heat_temperature, cool_temperature)
                # as entity state attributes, so schedule.get_schedule is required.
                block_data = find_active_block(schedule_blocks, time.time()) or {}
                heat_temp = block_data.get("heat_temperature")
                cool_temp = block_data.get("cool_temperature")
                block_temp = block_data.get("temperature")
            else:
                # Fallback when schedule.get_schedule is unavailable (non-schedule.* entity
                # or service failure). Works for temperature; heat/cool split will not resolve.
                heat_temp = state.attributes.get("heat_temperature")
                cool_temp = state.attributes.get("cool_temperature")
                block_temp = state.attributes.get("temperature")

            # Block values are unvalidated user YAML: implausible values are dropped
            # in favour of the comfort fallback (#395).
            from .utils.schedule_utils import sanitize_block_temp

            converter = partial(ha_temp_to_celsius, self.hass)
            area_id = room.get("area_id", "unknown")

            def _read(raw: Any, field: str) -> float | None:
                if raw is None:
                    return None
                val = sanitize_block_temp(raw, converter)
                if val is None:
                    self._warn_block_temp_rejected(area_id, field, raw)
                return val

            if heat_temp is not None or cool_temp is not None:
                h = _read(heat_temp, "heat_temperature")
                c = _read(cool_temp, "cool_temperature")
                return TargetTemps(
                    heat=h if h is not None else comfort_heat,
                    cool=c if c is not None else comfort_cool,
                )
            single = _read(block_temp, "temperature")
            if single is not None:
                return TargetTemps(heat=single, cool=single)  # single-point
            return TargetTemps(heat=comfort_heat, cool=comfort_cool)

        # Schedule is "off" -> eco or off
        if settings.get("schedule_off_action", "eco") == "off":
            return TargetTemps(heat=None, cool=None)
        return TargetTemps(heat=eco_heat, cool=eco_cool)

    async def async_room_added(self, room: dict) -> None:
        """Create entity platform entities for a newly added/updated room and refresh data."""
        area_id = room["area_id"]
        if not has_area(self.hass, area_id):
            # Resting (#494): the config is saved, entities come back with the area
            return
        has_covers = bool(room.get("covers"))

        has_energy_entities = _room_has_power_sensor(room)
        if area_id not in self._entity_areas and hasattr(self, "async_add_entities") and self.async_add_entities:
            from .sensor import _create_room_entities

            entities = _create_room_entities(self, area_id, room)
            self.async_add_entities(entities)
            self._entity_areas.add(area_id)
            if has_energy_entities:
                self._energy_entity_areas.add(area_id)
        elif (
            has_energy_entities
            and area_id not in self._energy_entity_areas
            and hasattr(self, "async_add_entities")
            and self.async_add_entities
        ):
            from .sensor import _create_room_energy_entities

            self.async_add_entities(_create_room_energy_entities(self, area_id))
            self._energy_entity_areas.add(area_id)

        if not has_energy_entities and area_id in self._energy_entity_areas:
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            energy_uids = {f"{DOMAIN}_{area_id}{suffix}" for suffix in ENERGY_ENTITY_SUFFIXES}
            for entity_entry in list(registry.entities.values()):
                if entity_entry.unique_id in energy_uids:
                    registry.async_remove(entity_entry.entity_id)
            self._energy_entity_areas.discard(area_id)
            self._energy_manager.remove_room(area_id)

        # Outdoor areas are sensor/analytics-only and must never expose a
        # canonical climate entity. If an existing room is converted to outdoor,
        # remove its previously registered climate immediately.
        if room.get("is_outdoor", False):
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            climate_uid = f"{DOMAIN}_{area_id}"
            for entity_entry in list(registry.entities.values()):
                if entity_entry.unique_id == climate_uid:
                    registry.async_remove(entity_entry.entity_id)
            self._climate_entity_areas.discard(area_id)
        elif (
            area_id not in self._climate_entity_areas
            and hasattr(self, "async_add_climate_entities")
            and self.async_add_climate_entities
        ):
            from .climate import _create_room_climates

            self.async_add_climate_entities(_create_room_climates(self, area_id))
            self._climate_entity_areas.add(area_id)

        if (
            not room.get("is_outdoor", False)
            and get_ac_eids(room.get("devices", []))
            and area_id not in self._fan_entity_areas
            and self.async_add_fan_entities
        ):
            from .fan import RoomMindFan

            self.async_add_fan_entities([RoomMindFan(self, area_id)])
            self._fan_entity_areas.add(area_id)

        if (
            area_id not in self._climate_control_switch_areas
            and hasattr(self, "async_add_switch_entities")
            and self.async_add_switch_entities
        ):
            from .switch import RoomMindClimateControlSwitch

            self.async_add_switch_entities([RoomMindClimateControlSwitch(self, area_id)])
            self._climate_control_switch_areas.add(area_id)

        if (
            not room.get("is_outdoor", False)
            and room.get("devices")
            and area_id not in self._heat_source_select_areas
            and self.async_add_select_entities
        ):
            from .select import RoomMindHeatSourceSelect

            self.async_add_select_entities([RoomMindHeatSourceSelect(self, area_id)])
            self._heat_source_select_areas.add(area_id)

        if not room.get("is_outdoor", False) and get_ac_eids(room.get("devices", [])):
            if area_id not in self._dry_entity_type_select_areas and self.async_add_select_entities:
                from .select import RoomMindDryEntityTypeSelect

                self.async_add_select_entities([RoomMindDryEntityTypeSelect(self, area_id)])
                self._dry_entity_type_select_areas.add(area_id)
            await self._async_sync_dry_entity(area_id, room)

        # Cover entities: only create when covers are configured.
        # Not removed on save — cleanup_orphaned_entities() handles that at startup
        # so brief config changes don't break user automations.
        if has_covers:
            if (
                area_id not in self._switch_entity_areas
                and hasattr(self, "async_add_switch_entities")
                and self.async_add_switch_entities
            ):
                from .switch import _create_room_switches

                self.async_add_switch_entities(_create_room_switches(self, area_id))
                self._switch_entity_areas.add(area_id)
            if (
                area_id not in self._binary_sensor_entity_areas
                and hasattr(self, "async_add_binary_sensor_entities")
                and self.async_add_binary_sensor_entities
            ):
                from .binary_sensor import _create_room_binary_sensors

                self.async_add_binary_sensor_entities(_create_room_binary_sensors(self, area_id))
                self._binary_sensor_entity_areas.add(area_id)
        # Not removed on save either, like the cover entities
        if (
            has_air_quality_sensor(room)
            and area_id not in self._air_quality_entity_areas
            and self.async_add_binary_sensor_entities
        ):
            from .binary_sensor import RoomMindAirQualitySensor

            self.async_add_binary_sensor_entities([RoomMindAirQualitySensor(self, area_id)])
            self._air_quality_entity_areas.add(area_id)
        if (
            has_indoor_ac(room)
            and area_id not in self._energy_hold_entity_areas
            and self.async_add_binary_sensor_entities
        ):
            from .binary_sensor import RoomMindEnergySuspendedSensor

            self.async_add_binary_sensor_entities([RoomMindEnergySuspendedSensor(self, area_id)])
            self._energy_hold_entity_areas.add(area_id)

        await self.async_request_refresh()

    async def _async_sync_dry_entity(self, area_id: str, room: dict) -> None:
        """Create the selected Dry endpoint and remove the other representation."""
        from homeassistant.helpers import entity_registry as er

        selected_type = room.get("dry_entity_type", "switch")
        other_type = "humidifier" if selected_type == "switch" else "switch"
        other_entity_id = f"{other_type}.{DOMAIN}_{area_id}_dehumidification"
        registry = er.async_get(self.hass)
        if registry.async_get(other_entity_id):
            registry.async_remove(other_entity_id)

        if selected_type == "humidifier":
            self._dry_switch_entity_areas.discard(area_id)
            if area_id not in self._dry_humidifier_entity_areas and self.async_add_humidifier_entities:
                from .humidifier import RoomMindDryDehumidifier

                self.async_add_humidifier_entities([RoomMindDryDehumidifier(self, area_id)])
                self._dry_humidifier_entity_areas.add(area_id)
            return

        self._dry_humidifier_entity_areas.discard(area_id)
        if area_id not in self._dry_switch_entity_areas and self.async_add_switch_entities:
            from .switch import RoomMindDrySwitch

            self.async_add_switch_entities([RoomMindDrySwitch(self, area_id)])
            self._dry_switch_entity_areas.add(area_id)

    async def _async_record_recent_temps(self, room_states: dict[str, dict]) -> None:
        """Feed the short series the dashboard cards draw; seeded from the history once per room."""
        now = time.time()
        for area_id, rs in room_states.items():
            if self.recent_temps.needs_seed(area_id) and self._history_store:
                try:
                    rows = await self.hass.async_add_executor_job(
                        self._history_store.read_detail, area_id, RECENT_WINDOW_S
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Room '%s': reading recent history failed", area_id, exc_info=True)
                    rows = []
                self.recent_temps.seed(area_id, rows, now)
                self._comfort_history.setdefault(area_id, ComfortHistory()).seed(rows, now)
            target = self.recent_temps.target_for(
                area_id, rs.get("mode"), rs.get("heat_target"), rs.get("target_temp"), rs.get("cool_target")
            )
            self.recent_temps.add(area_id, now, rs.get("current_temp"), target)

    async def async_room_removed(self, area_id: str) -> None:
        """Remove sensor entities for a deleted room and refresh data."""
        self._forget_room(area_id)
        self._model_manager.remove_room(area_id)
        if self._history_store:
            await self.hass.async_add_executor_job(self._history_store.remove_room, area_id)

        await self.async_request_refresh()

    def _forget_room(self, area_id: str) -> None:
        """Remove a room's entities and its run state; its learned model and history stay."""
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)

        # Remove entities owned by exactly this area. Exact-match the known
        # per-room suffixes so a shorter area_id (e.g. `bedroom`) does not also
        # remove a longer room's entities (`bedroom_2_l_*`). (#340)
        owned_uids = _room_entity_unique_ids(area_id)
        entries_to_remove = [
            entity_entry.entity_id
            for entity_entry in registry.entities.values()
            if entity_entry.platform == DOMAIN
            and isinstance(entity_entry.unique_id, str)
            and entity_entry.unique_id in owned_uids
        ]

        for entity_id in entries_to_remove:
            registry.async_remove(entity_id)

        # Clean up in-memory state
        self._window_manager.remove_room(area_id)
        self._window_impact_manager.remove_room(area_id)
        self._previous_modes.pop(area_id, None)
        self._last_valid_temps.pop(area_id, None)
        self._manual_starts.pop(area_id, None)
        self._last_heat_source.pop(area_id, None)
        self._power_wait_fallback.pop(area_id, None)
        self._vacation_mold.pop(area_id, None)

        self.recent_temps.forget(area_id)
        self._adaptive_fan_trend.reset(area_id)
        self._adaptive_fan_manual_until.pop(area_id, None)
        self._swing_manual_until.pop(area_id, None)
        self._swing_before_night = {k: v for k, v in self._swing_before_night.items() if k[0] != area_id}
        self._swing_attempts = {key: value for key, value in self._swing_attempts.items() if key[0] != area_id}
        self._adaptive_fan_attempts = {
            key: value for key, value in self._adaptive_fan_attempts.items() if key[0] != area_id
        }
        self._had_valid_temp.discard(area_id)
        self._startup_guard_warned.discard(area_id)
        self._block_temp_warned = {k for k in self._block_temp_warned if k[0] != area_id}
        self._air_quality_entity_areas.discard(area_id)
        self._energy_hold_entity_areas.discard(area_id)
        self._air_quality.remove_room(area_id)
        self._ekf_training.remove_room(area_id)
        self._model_inputs.remove_room(area_id)
        self._pending_predictions.pop(area_id, None)
        self._preconditioning_started_at.pop(area_id, None)
        self._residual_tracker.remove_room(area_id)
        self._residual_learner.remove_room(area_id)
        self._afterglow_reading.remove_room(area_id)
        self._cover_orchestrator.remove_room(area_id)
        self._entity_areas.discard(area_id)
        self._energy_entity_areas.discard(area_id)
        self._mode_on_since.pop(area_id, None)
        self._switch_entity_areas.discard(area_id)
        self._climate_control_switch_areas.discard(area_id)
        self._dry_switch_entity_areas.discard(area_id)
        self._dry_humidifier_entity_areas.discard(area_id)
        self._dry_entity_type_select_areas.discard(area_id)
        self._heat_source_select_areas.discard(area_id)
        self._binary_sensor_entity_areas.discard(area_id)
        self._climate_entity_areas.discard(area_id)
        self._fan_entity_areas.discard(area_id)
        self._energy_manager.remove_room(area_id)
        self._mold_active_strategies.pop(area_id, None)
        self._mold_restore_modes.pop(area_id, None)
        self._mold_dry_original_modes.pop(area_id, None)
        self._airing_rooms.discard(area_id)
        self._mold_bootstrapped.discard(area_id)
        self._mold_exposure.pop(area_id, None)
        self._mold_exposure_at.pop(area_id, None)
        self._heat_source_states.pop(area_id, None)
        self._heat_source_strategies.pop(area_id, None)
        self._strategy_unusable_since.pop(area_id, None)
        self._insufficient_since.pop(area_id, None)
        self._strategy_fallback.pop(area_id, None)
        self._boiler_standin_acs.pop(area_id, None)
        self._support_heat_until.pop(area_id, None)
        self._comfort_history.pop(area_id, None)
        self.adaptive_comfort.remove_room(area_id)
        self.room_comfort.pop(area_id, None)
        self._capacity_waiting_since.pop(area_id, None)
        self._capacity_quiet_since.pop(area_id, None)

    def async_sync_pet_entities(self) -> None:
        """Add or remove the Pet Comfort entities after its settings changed."""
        from homeassistant.helpers import entity_registry as er

        from .binary_sensor import create_pet_binary_sensors
        from .sensor import create_pet_sensors
        from .switch import create_pet_switches

        wanted = pet_entity_unique_ids(self.hass.data[DOMAIN]["store"].get_settings())
        gone = self._pet_entity_uids - wanted
        if gone:
            registry = er.async_get(self.hass)
            for entry in list(registry.entities.values()):
                if entry.platform == DOMAIN and entry.unique_id in gone:
                    registry.async_remove(entry.entity_id)
            self._pet_entity_uids -= gone
        for add, create in (
            (self.async_add_entities, create_pet_sensors),
            (self.async_add_binary_sensor_entities, create_pet_binary_sensors),
            (self.async_add_switch_entities, create_pet_switches),
        ):
            if add and (entities := create(self)):
                add(entities)

    def new_pet_entity(self, suffix: str) -> bool:
        """Whether the global Pet Comfort entity *suffix* is wanted and missing; it counts as created then."""
        uid = f"{DOMAIN}_{suffix}"
        if uid in self._pet_entity_uids or uid not in pet_entity_unique_ids(
            self.hass.data[DOMAIN]["store"].get_settings()
        ):
            return False
        self._pet_entity_uids.add(uid)
        return True

    def cleanup_orphaned_entities(self) -> None:
        """Remove entities that no longer match any registered entity type.

        Called at startup to clean up entities from removed features.
        """
        from homeassistant.helpers import entity_registry as er

        store = self.hass.data[DOMAIN]["store"]
        # A resting room (area deleted, also while HA was stopped) owns no entity (#494)
        rooms = rooms_with_area(self.hass, store.get_rooms())
        registry = er.async_get(self.hass)

        to_remove: list[str] = []
        for entity_entry in registry.entities.values():
            # Foreign platforms (e.g. input_boolean helpers) can share the roommind_ prefix (#433).
            if entity_entry.platform != DOMAIN:
                continue
            uid = entity_entry.unique_id
            if not isinstance(uid, str) or not uid.startswith(f"{DOMAIN}_"):
                continue
            if uid in GLOBAL_ENTITY_UNIQUE_IDS or uid in pet_entity_unique_ids(store.get_settings()):
                continue
            # By domain too: a room whose id is "heat_source_choice" has the same uid for its climate
            if entity_entry.domain == "select" and uid in GLOBAL_SELECT_UNIQUE_IDS:
                continue

            # Match uid to an owning room via exact suffix matching (#340).
            parts = uid.removeprefix(f"{DOMAIN}_")
            match = _match_room_entity(parts, rooms)

            if match is None:
                # No room owns this uid — removed room or removed feature.
                to_remove.append(entity_entry.entity_id)
                continue

            area_id, suffix = match
            if suffix == "" and rooms[area_id].get("is_outdoor", False):
                # Canonical climate is invalid for outdoor areas.
                to_remove.append(entity_entry.entity_id)
                continue
            if suffix in AIR_QUALITY_ENTITY_SUFFIXES and not has_air_quality_sensor(rooms[area_id]):
                to_remove.append(entity_entry.entity_id)
                continue
            if suffix == "_energy_suspended" and not has_indoor_ac(rooms[area_id]):
                to_remove.append(entity_entry.entity_id)
                continue
            if suffix in COVER_ENTITY_SUFFIXES and not rooms[area_id].get("covers"):
                # Cover entity for a room without covers configured — orphaned.
                to_remove.append(entity_entry.entity_id)
                continue
            if suffix in ENERGY_ENTITY_SUFFIXES and not _room_has_power_sensor(rooms[area_id]):
                # Energy sensors are invalid without an explicitly configured AC power sensor.
                to_remove.append(entity_entry.entity_id)
            if suffix == "_dehumidification":
                room = rooms[area_id]
                expected_domain = room.get("dry_entity_type", "switch")
                if (
                    not get_ac_eids(room.get("devices", []))
                    or entity_entry.entity_id.split(".", 1)[0] != expected_domain
                ):
                    to_remove.append(entity_entry.entity_id)
            if suffix == "_dry_entity_type" and not get_ac_eids(rooms[area_id].get("devices", [])):
                to_remove.append(entity_entry.entity_id)
            if suffix == "_fan" and not get_ac_eids(rooms[area_id].get("devices", [])):
                to_remove.append(entity_entry.entity_id)

        for eid in to_remove:
            _LOGGER.info("Removing orphaned entity: %s", eid)
            registry.async_remove(eid)

    # ------------------------------------------------------------------
    # Public thermal API
    # ------------------------------------------------------------------

    def reset_thermal_room(self, area_id: str) -> None:
        """Reset thermal model, EKF state, and residual tracking for one room."""
        self._model_manager.remove_room(area_id)
        self._ekf_training.last_temps.pop(area_id, None)
        self._residual_tracker.clear_room(area_id)
        self._residual_learner.remove_room(area_id)
        self._afterglow_reading.remove_room(area_id)

    def reset_thermal_all(self) -> list[str]:
        """Reset all thermal models. Returns list of affected room IDs."""
        room_ids = self._model_manager.get_room_ids()
        self._model_manager = RoomModelManager()
        self._ekf_training.set_model_manager(self._model_manager)
        self._cover_orchestrator.set_model_manager(self._model_manager)
        self._ekf_training.last_temps.clear()
        self._residual_tracker.clear_all()
        self._residual_learner.clear_all()
        self._afterglow_reading.clear_all()
        return room_ids

    def boost_learning(self, area_id: str) -> int:
        """Boost EKF covariance for a room. Returns n_observations."""
        return self._model_manager.boost_learning(area_id)

    def reset_heat_source_response(self, area_id: str, source: str) -> bool:
        """Forget one source's learned rate in a room (P1); False without a model."""
        self._insufficient_since.pop(area_id, None)  # a verdict on the old rate ends with it
        return self._model_manager.reset_source(area_id, source)

    def clear_cover_override(self, area_id: str) -> None:
        """Clear a user cover override so automatic cover control resumes."""
        self._cover_orchestrator.clear_user_override(area_id)

    @property
    def history_store(self) -> HistoryStore | None:
        """Access to history store for cleanup operations."""
        return self._history_store

    # ------------------------------------------------------------------
    # Master device control
    # ------------------------------------------------------------------

    @staticmethod
    def _boiler_valves_per_room(demand_rooms: set[str], rooms: dict) -> dict[str, int]:
        """Radiator valves in each room asking the boiler for heat (weights the start quorum)."""
        return {area_id: len(get_trv_eids(rooms.get(area_id, {}).get("devices", []))) for area_id in demand_rooms}

    @property
    def support_valves(self) -> set[str]:
        """Radiator valves held open for the boiler, or not seen closed again yet."""
        return self._boiler_manager.support_valves

    def _boiler_support_candidates(
        self, rooms: dict[str, dict], room_states: dict[str, dict], settings: dict
    ) -> dict[str, str | None]:
        """Valves the user lets the boiler open up to a room temperature, the preferred ones first.

        The value is why the room cannot lend its valve now, None when it can.
        """
        ranked: list[tuple[tuple[bool, float, float, str], str | None]] = []
        in_use = self.support_valves if self._boiler_manager.heat_available else set()
        for area_id, room in rooms.items():
            for device in room.get("devices", []):
                eid, cap = device.get("entity_id"), device.get("boiler_support_max_temp")
                if not eid or cap is None or device.get("type") != DEVICE_TYPE_TRV:
                    continue
                state = room_states.get(area_id, {})
                # The room's own sensor, and what it says now: the one in the valve sits beside the
                # radiator, and a remembered reading does not tell when the limit is reached
                temp = self._read_room_sensors(room, area_id)[1] if room.get("temperature_sensor") else None
                blocked: str | None = None
                if (
                    not state
                    or room.get("is_outdoor")
                    or not room.get("climate_control_enabled", True)
                    or not settings.get("climate_control_active", True)
                    or state.get("force_off")
                    or state.get("commanded_mode") == MODE_COOLING
                ):
                    blocked = "room_off"
                elif state.get("window_open") or state.get("window_pending"):
                    blocked = "window_open"
                elif temp is None or self._room_sensor_is_stale(room):
                    blocked = "no_temperature"
                elif temp >= cap if eid in in_use else temp > cap - SUPPORT_START_MARGIN:
                    blocked = "too_warm"
                elif is_held(eid):
                    blocked = "suspended"
                elif self._valve_manager.is_entity_cycling(eid):
                    blocked = "cycling"
                target = state.get("heat_target")
                below = temp is not None and target is not None and temp < target
                wall = state.get("mold_surface_rh") or 0.0
                ranked.append(((not below, -wall, (temp or 0.0) - cap, eid), blocked))
        return {key[-1]: blocked for key, blocked in sorted(ranked, key=lambda entry: entry[0])}

    def _boiler_demand_rooms(
        self, room_states: dict[str, dict], rooms_config: dict[str, dict], settings: dict
    ) -> set[str]:
        """Collect actual radiator demand, including rooms without source orchestration.

        A central boiler must not depend on the optional heat-source planner:
        ordinary TRV-only rooms and legacy primary/secondary plans need it too.
        """
        if not settings.get("climate_control_active", True) or not settings.get("boiler_entity"):
            return set()
        demand: set[str] = set()
        for area_id, room in rooms_config.items():
            if room.get("is_outdoor") or not room.get("climate_control_enabled", True):
                continue
            if not get_trv_eids(room.get("devices", [])):
                continue
            state = room_states.get(area_id, {})
            if state.get("commanded_mode") != MODE_HEATING or state.get("window_open") or state.get("force_off"):
                continue
            if room.get("heat_source_orchestration", False):
                source = state.get("active_heat_sources")
                # Legacy plans name the radiator source 'primary'; native
                # plans use 'boiler'. Unknown selections fail closed.
                if source is not None and source not in ("primary", "both", "boiler", "hybrid"):
                    continue
            demand.add(area_id)
        return demand

    def _collect_member_room_modes(
        self,
        members: list[str],
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> list[str]:
        """Collect room modes for rooms containing group member devices.

        When heat-source orchestration is active for a room, the room is
        only counted if the orchestration decision includes this group's
        device types.  Prevents a boiler master from activating when only
        the AC (secondary) is heating, and vice versa. (#168)
        """
        if not settings.get("climate_control_active", True):
            return []
        member_set = set(members)
        modes: list[str] = []
        for area_id, room in rooms_config.items():
            if not room.get("climate_control_enabled", True):
                continue
            if room.get("is_outdoor", False):
                continue
            device_eids = {d.get("entity_id", "") for d in room.get("devices", [])}
            if not (device_eids & member_set):
                continue
            rs = room_states.get(area_id)
            if not rs:
                continue
            commanded = rs.get("commanded_mode", rs.get("mode", MODE_IDLE))

            # Orchestration filter (heating only): skip this room when its
            # active heat sources don't include this group's device types.
            if (
                commanded == MODE_HEATING
                and room.get("heat_source_orchestration", False)
                and not room_contributes_to_group(room.get("devices", []), member_set, rs.get("active_heat_sources"))
                # A boiler stand-in keeps its radiator label (quorum); its running heads still count
                and not (
                    rs.get("heat_source_reason") == "boiler_waiting_ac_fallback"
                    and self._boiler_standin_acs.get(area_id, set()) & member_set
                )
            ):
                continue

            if commanded == MODE_IDLE and rs.get("compressor_protection_reason") == "modulating":
                # Its head still heats: one mode for all must keep the group in heat under it
                commanded = MODE_HEATING
            modes.append(commanded)
        return modes

    def _waiting_for_first_reading(self, area_id: str) -> bool:
        """True while a room has had no valid reading since startup, within the grace period."""
        return area_id not in self._had_valid_temp and self._in_startup_grace_period()

    def _in_startup_grace_period(self) -> bool:
        """Return whether RoomMind is still allowing HA states to settle after startup."""
        return time.monotonic() - self._startup_ts < MAX_SENSOR_STALENESS

    def _any_member_room_waiting(self, members: list[str], rooms_config: dict[str, dict]) -> bool:
        """Return True when a member room has no temperature reading or window state yet."""
        member_set = set(members)
        for area_id, room in rooms_config.items():
            waiting_for_temp = bool(room.get("temperature_sensor")) and self._waiting_for_first_reading(area_id)
            if not waiting_for_temp and not self._window_manager.is_pending(area_id):
                continue
            if room.get("is_outdoor", False) or not room.get("climate_control_enabled", True):
                continue
            device_eids = {d.get("entity_id", "") for d in room.get("devices", [])}
            if device_eids & member_set:
                return True
        return False

    def _resolve_master_hvac_mode(self, master_entity: str, action: str) -> str | None:
        """Map action to supported hvac_mode for master entity. Returns None if unsupported."""
        state = self.hass.states.get(master_entity)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        supported = state.attributes.get("hvac_modes", [])
        if action == "idle":
            if "off" in supported:
                return "off"
            _LOGGER.warning(
                "Master '%s': 'off' not supported, cannot turn idle (available: %s)",
                master_entity,
                supported,
            )
            return None
        if action in supported:
            return action
        if "heat_cool" in supported:
            return "heat_cool"
        if "auto" in supported:
            return "auto"
        _LOGGER.warning(
            "Master '%s': mode '%s' not supported (available: %s)",
            master_entity,
            action,
            supported,
        )
        return None

    async def _async_wake_member_zone(
        self,
        group: CompressorGroupConfig,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
    ) -> str | None:
        """Pre-activate a member zone for ducted multi-zone systems.

        Ducted systems (e.g. AirTouch) require at least one active zone
        before the outdoor unit can start.  When all zones are off, set
        one to fan_only (always available) to enable outdoor unit startup.
        Returns the woken zone; the caller marks it active only once the
        master has actually started.
        """
        for eid in group.members:
            state = self.hass.states.get(eid)
            if state is not None and state.state not in ("off", "unavailable", "unknown"):
                return None

        member_set = set(group.members)
        wake_eid: str | None = None

        for area_id, room in rooms_config.items():
            if not room.get("climate_control_enabled", True):
                continue
            if room.get("is_outdoor", False):
                continue
            rs = room_states.get(area_id)
            if not rs:
                continue
            commanded = rs.get("commanded_mode", rs.get("mode", MODE_IDLE))
            if commanded == MODE_IDLE:
                continue
            for dev in room.get("devices", []):
                eid = dev.get("entity_id", "")
                if eid not in member_set or is_held(eid):
                    continue
                zone_state = self.hass.states.get(eid)
                if zone_state and "fan_only" in (zone_state.attributes.get("hvac_modes") or []):
                    wake_eid = eid
                    break
            if wake_eid:
                break

        if not wake_eid:
            for eid in group.members:
                if is_held(eid):
                    continue
                zone_state = self.hass.states.get(eid)
                if zone_state and "fan_only" in (zone_state.attributes.get("hvac_modes") or []):
                    wake_eid = eid
                    break

        if not wake_eid:
            _LOGGER.debug(
                "Group '%s': no zone supports fan_only for pre-activation",
                group.name,
            )
            return None

        try:
            if not await async_climate_call(
                self.hass,
                "set_hvac_mode",
                {"entity_id": wake_eid, "hvac_mode": "fan_only"},
                blocking=True,
                context=make_roommind_context(),
            ):
                return None
            _LOGGER.debug(
                "Master '%s' (group '%s'): pre-activated zone '%s' (fan_only)",
                group.master_entity,
                group.name,
                wake_eid,
            )
            return wake_eid
        except Exception:
            _LOGGER.warning(
                "Master '%s' (group '%s'): failed to pre-activate zone '%s'",
                group.master_entity,
                group.name,
                wake_eid,
                exc_info=True,
            )
        return None

    async def _async_control_master_devices(
        self,
        room_states: dict[str, dict],
        rooms_config: dict[str, dict],
        settings: dict,
    ) -> None:
        """Control master devices based on aggregate demand from member rooms.

        Groups with master_entity get climate commands + optional script.
        Groups with only action_script (no master_entity) get script-only mode.
        """
        if not settings.get("climate_control_active", True):
            return
        for gid, group in self._compressor_manager.get_groups().items():
            if settings.get("boiler_entity") and group.master_entity == settings["boiler_entity"]:
                # The dedicated boiler manager must be the *only* writer of
                # this entity. Its bypass-open and startup-delay interlocks
                # must never be bypassed by compressor master switching.
                continue
            if not group.master_entity and not group.action_script and not group.enforce_uniform_mode:
                continue
            try:
                has_master = bool(group.master_entity)

                # 1. Check master entity availability (only when configured)
                master_state = None
                if has_master:
                    master_state = self.hass.states.get(group.master_entity)
                    if master_state is None or master_state.state in (
                        "unavailable",
                        "unknown",
                    ):
                        _LOGGER.warning(
                            "Master '%s' (group '%s'): entity unavailable, skipping",
                            group.master_entity,
                            group.name,
                        )
                        continue

                # 2. Collect member room modes
                modes = self._collect_member_room_modes(
                    group.members,
                    room_states,
                    rooms_config,
                    settings,
                )

                # 3. Resolve desired action
                new_action = resolve_master_action(
                    modes,
                    group.conflict_resolution,
                    self.outdoor_temp_effective,
                    settings.get("outdoor_heating_max", DEFAULT_OUTDOOR_HEATING_MAX),
                )

                # Startup guard: don't idle the master while a member room is
                # still waiting for its first temperature reading.
                if new_action == "idle" and self._any_member_room_waiting(group.members, rooms_config):
                    continue

                # 4. Get previous state for transition detection
                state = self._compressor_manager.get_state(gid)
                prev_action = state.master_action if state else None

                # 5. Control master climate entity (when configured)
                if has_master:
                    # Min-run/min-off guard: prevent master short-cycling
                    if not self._compressor_manager.check_master_can_switch(gid, new_action):
                        continue

                    resolved_mode = self._resolve_master_hvac_mode(group.master_entity, new_action)

                    # Skip when mode is unsupported
                    if resolved_mode is None:
                        if new_action == "idle":
                            # Master cannot idle: stop forcing members to its mode,
                            # but record no physical master transition.
                            self._compressor_manager.set_demand_action(gid, new_action)
                        else:
                            _LOGGER.warning(
                                "Master '%s' (group '%s'): cannot resolve mode for action '%s', skipping",
                                group.master_entity,
                                group.name,
                                new_action,
                            )
                        continue

                    # Redundancy check — compare resolved mode with actual entity state
                    if master_state is not None and master_state.state == resolved_mode:
                        self._compressor_manager.set_master_action(gid, new_action)
                        # Still call script if action changed
                        if new_action != prev_action and group.action_script:
                            await self._call_action_script(group, state, new_action)
                        continue

                    # Pre-activate a zone for ducted multi-zone systems where
                    # the outdoor unit requires at least one active zone (#135).
                    woken_zone = None
                    if new_action != "idle" and (prev_action is None or prev_action == "idle"):
                        woken_zone = await self._async_wake_member_zone(group, room_states, rooms_config)

                    # Send climate command
                    try:
                        await async_climate_call(
                            self.hass,
                            "set_hvac_mode",
                            {
                                "entity_id": group.master_entity,
                                "hvac_mode": resolved_mode,
                            },
                            blocking=True,
                            context=make_roommind_context(),
                        )
                    except Exception:
                        _LOGGER.warning(
                            "Master '%s' (group '%s'): failed to set hvac_mode '%s'",
                            group.master_entity,
                            group.name,
                            resolved_mode,
                            exc_info=True,
                        )
                        continue  # don't update state on failed command
                    if woken_zone:
                        self._compressor_manager.update_member(woken_zone, True)

                # 6. Call action script on transition
                if new_action != prev_action and group.action_script:
                    await self._call_action_script(group, state, new_action)

                # 7. Update state + log transition
                if new_action != prev_action:
                    label = group.master_entity or group.action_script or f"group:{group.id}"
                    _LOGGER.info(
                        "Master '%s' (group '%s'): %s -> %s",
                        label,
                        group.name,
                        prev_action,
                        new_action,
                    )
                self._compressor_manager.set_master_action(gid, new_action)

            except Exception:
                _LOGGER.warning(
                    "Master device control failed for group '%s'",
                    group.name,
                    exc_info=True,
                )

    async def _call_action_script(
        self,
        group: CompressorGroupConfig,
        state: CompressorGroupState | None,
        new_action: str,
    ) -> None:
        """Call the group's action script with transition variables."""
        script_state = self.hass.states.get(group.action_script)
        if script_state is None:
            _LOGGER.warning(
                "Master group '%s': action script '%s' not found",
                group.name,
                group.action_script,
            )
            return
        try:
            await self.hass.services.async_call(
                "script",
                "turn_on",
                {
                    "entity_id": group.action_script,
                    "variables": {
                        "action": new_action,
                        "master_entity": group.master_entity,
                        "members": group.members,
                        "active_members": [eid for eid in group.members if state and eid in state.active_members],
                    },
                },
                blocking=False,
                context=make_roommind_context(),
            )
        except Exception:
            _LOGGER.warning(
                "Master group '%s': action script '%s' failed",
                group.name,
                group.action_script,
                exc_info=True,
            )
