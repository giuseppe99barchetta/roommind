"""Sensor platform for RoomMind."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import RoomMindCoordinator, _get_room_display_name, _room_has_power_sensor
from .managers.adaptive_comfort_manager import adaptive_target_attributes
from .utils.area_utils import rooms_with_area


def _create_room_energy_entities(coordinator: RoomMindCoordinator, area_id: str) -> list[SensorEntity]:
    """Create sensors backed by a configured AC consumption sensor."""
    return [
        RoomMindPowerSensor(coordinator, area_id),
        RoomMindEnergyTodaySensor(coordinator, area_id),
        RoomMindPredictedPowerSensor(coordinator, area_id),
        RoomMindPredictedEnergySensor(coordinator, area_id),
        RoomMindPredictedEnergyConfidenceSensor(coordinator, area_id),
        RoomMindEnergyCostTodaySensor(coordinator, area_id),
        RoomMindPredictedEnergyCostSensor(coordinator, area_id),
        RoomMindACEfficiencySensor(coordinator, area_id),
    ]


def _create_room_entities(
    coordinator: RoomMindCoordinator, area_id: str, room: dict | None = None
) -> list[SensorEntity]:
    """Create room sensors, adding energy entities only when they are meaningful."""
    if room is None:
        store = coordinator.hass.data[DOMAIN]["store"]
        room = store.get_room(area_id) or {}
    entities: list[SensorEntity] = [
        RoomMindTargetTemperatureSensor(coordinator, area_id),
        RoomMindModeSensor(coordinator, area_id),
        RoomMindComfortScoreSensor(coordinator, area_id),
        RoomMindHeatSourceSensor(coordinator, area_id),
        RoomMindHeatSourceReasonSensor(coordinator, area_id),
        RoomMindMoldSurfaceHumiditySensor(coordinator, area_id),
        RoomMindMoldExposureSensor(coordinator, area_id),
        RoomMindDehumidifierStatusSensor(coordinator, area_id),
        RoomMindAdaptiveComfortSensor(coordinator, area_id),
    ]
    if _room_has_power_sensor(room):
        entities.extend(_create_room_energy_entities(coordinator, area_id))
    return entities


def create_pet_sensors(coordinator: RoomMindCoordinator) -> list[SensorEntity]:
    """The occupancy sensor, when Pet Comfort Mode is on and it does not exist yet."""
    return [RoomMindOccupancyModeSensor(coordinator)] if coordinator.new_pet_entity("occupancy_mode") else []


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind sensor entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]

    # Store the callback on the coordinator so dynamic entity creation works
    coordinator.async_add_entities = async_add_entities

    # Create entities for rooms that already exist in the store
    rooms = rooms_with_area(hass, store.get_rooms())
    entities: list[SensorEntity] = []
    for area_id, room in rooms.items():
        entities.extend(_create_room_entities(coordinator, area_id, room))
        coordinator._entity_areas.add(area_id)
        if _room_has_power_sensor(room):
            coordinator._energy_entity_areas.add(area_id)
    entities.extend(
        [
            RoomMindBoilerDemandSensor(coordinator),
            RoomMindBoilerOpenValvesSensor(coordinator),
            RoomMindAvailablePowerSensor(coordinator),
            RoomMindReservedPowerSensor(coordinator),
            *create_pet_sensors(coordinator),
        ]
    )
    if entities:
        async_add_entities(entities)


class _RoomMindBaseSensor(CoordinatorEntity, SensorEntity):
    """Base class for all RoomMind room sensors."""

    _attr_has_entity_name = True
    _data_key: str  # Key in the room state dict (e.g. "current_temp")

    def __init__(
        self,
        coordinator: RoomMindCoordinator,
        area_id: str,
        suffix: str,
        name_label: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_{suffix}"
        self._attr_name = f"{_get_room_display_name(coordinator.hass, area_id)} {name_label}"
        self.entity_id = f"sensor.{DOMAIN}_{area_id}_{suffix}"

    @property
    def native_value(self) -> float | str | None:
        """Return the sensor value from the coordinator data."""
        room = self.coordinator.data.get("rooms", {}).get(self._area_id)
        if room:
            val = room.get(self._data_key)
            return val if isinstance(val, (float, int, str)) else None
        return None


class RoomMindTargetTemperatureSensor(_RoomMindBaseSensor):
    """Sensor showing the target temperature for a RoomMind room."""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _data_key = "target_temp"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "target_temp", "Target Temperature")

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """What set the target and the room's pet targets while Pet Comfort Mode is on, and why
        Adaptive Thermal Comfort raised it."""
        room = (self.coordinator.data or {}).get("rooms", {}).get(self._area_id) or {}
        attributes: dict[str, Any] = adaptive_target_attributes(room)
        if "pet_heat_target" in room:
            config = self.coordinator.hass.data[DOMAIN]["store"].get_room(self._area_id) or {}
            attributes |= {
                "target_reason": room.get("target_reason") or None,
                "pet_heat_target": room["pet_heat_target"],
                "pet_cool_target": room.get("pet_cool_target"),
                "pet_priority": bool(config.get("pet_priority", False)),
                "pet_comfort_starts": _iso(self.coordinator.occupancy.status.activation_at),
            }
        return attributes or None


def _iso(timestamp: float | None) -> str | None:
    return None if timestamp is None else dt_util.utc_from_timestamp(timestamp).isoformat()


class RoomMindModeSensor(_RoomMindBaseSensor):
    """Sensor showing the current mode for a RoomMind room."""

    _data_key = "mode"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "mode", "Mode")

    @property
    def native_value(self) -> str | None:
        """Show physical dehumidification even when thermal control is idle."""
        room = self.coordinator.data.get("rooms", {}).get(self._area_id)
        if room:
            val = room.get("mode", "idle")
            if val == "idle" and room.get("humidity_action") == "dehumidifying":
                return "dehumidifying"
            return str(val) if val is not None else "idle"
        return "idle"


class RoomMindComfortScoreSensor(_RoomMindBaseSensor):
    """Expose the existing comfort assessment, without controlling or notifying devices."""

    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:home-heart"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "comfort_score", "Comfort Score")

    def _room_state(self) -> dict:
        return self.coordinator.data.get("rooms", {}).get(self._area_id) or {}

    @property
    def native_value(self) -> int | float | None:
        """Use the same score as the room dashboard; never invent a missing score."""
        assessment = self._room_state().get("comfort_score") or {}
        value = assessment.get("score")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100:
            return value
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose reasons and policy context for downstream, notification-only consumers."""
        room = self._room_state()
        assessment = room.get("comfort_score") or {}
        if self.native_value is None:
            return {}
        breakdown = assessment.get("breakdown") or {}
        reasons = [{"factor": factor, **detail} for factor, detail in breakdown.items() if detail.get("penalty", 0) > 0]
        # Consumers must defer humidity, mould, window and air-quality notifications
        # to existing policies. These are routing hints, not HVAC commands.
        routes = {
            "temperature": "thermal",
            "humidity": "humidity",
            "window": "window",
            "air_quality": "air_quality_or_mold",
            "anomalies": "anomaly",
            "below_target": "thermal",
            "stability": "thermal",
        }
        quality = assessment.get("data_quality") or {}
        return {
            "label": assessment.get("label"),
            # How far the score can be trusted, and whether the setpoint itself is reached (P2)
            "data_quality": quality.get("level"),
            "data_quality_reasons": quality.get("reasons") or [],
            "target_status": (assessment.get("target") or {}).get("status"),
            "factors": assessment.get("factors") or {},
            "breakdown": breakdown,
            "reasons": reasons,
            "advice_topics": [routes[r["factor"]] for r in reasons if r["factor"] in routes],
            **{
                key: room[key]
                for key in (
                    "mode",
                    "humidity_action",
                    "window_open",
                    "presence_away",
                    "force_off",
                    "night_mode_active",
                    "active_profile",
                    "target_reason",
                    "compressor_protection_active",
                    "compressor_protection_reason",
                    "power_budget_blocked",
                    "power_budget_reason",
                    "boiler_wait",
                    "boiler_wait_reason",
                    "preconditioning_active",
                    "airing_recommended",
                    "mold_risk_level",
                    "air_quality_bad",
                )
                if key in room
            },
        }


class RoomMindHeatSourceSensor(_RoomMindBaseSensor):
    _data_key = "heat_source"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "heat_source", "Heat Source")


class RoomMindHeatSourceReasonSensor(_RoomMindBaseSensor):
    _data_key = "heat_source_reason"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "heat_source_reason", "Heat Source Reason")


class RoomMindMoldSurfaceHumiditySensor(_RoomMindBaseSensor):
    """Estimated RH on the room's coldest wall spot (calibrated by mold_f_rsi)."""

    _data_key = "mold_surface_rh"
    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:wall"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "mold_surface_humidity", "Wall Surface Humidity")


class RoomMindMoldExposureSensor(_RoomMindBaseSensor):
    """Hours in the last 7 days with the coldest wall at or above 80 % RH."""

    _data_key = "mold_exposure_hours_7d"
    _attr_native_unit_of_measurement = "h"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:water-alert"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "mold_exposure_7d", "Mold Exposure 7 Days")


def dehumidifier_status(status: dict | None) -> tuple[str, dict[str, Any]]:
    """Summarise why the room's dehumidifier runs or not, in one state.

    States: ``no_device``, ``running``, ``laundry``, ``starting``, ``idle`` or the
    pause reason RoomMind already tracks (``manual``, ``window_open``, ``window_unknown``,
    ``window_recovery``, ``night``,
    ``overdry``, ``power_budget``, ``min_off``, ``min_run``, ``humidity_floor``,
    ``sensor``, ``unavailable``, ``disabled``, ``power_shed``, ``night_no_quiet_speed``,
    ``night_fan_stuck``, ``vacation_limit``, ``vacation_schedule``, ``error``). The attributes carry
    why the last run started and stopped and today's usage, to rebuild decisions.
    """
    status = status or {}
    devices = status.get("devices") or []
    request = status.get("request")
    if not devices:
        return "no_device", {"request": request}
    assigned = status.get("assigned_entity_id")
    device = next((d for d in devices if d.get("entity_id") == assigned), devices[0])
    reason = device.get("reason")
    if device.get("state") == "on":
        state = "manual" if reason == "manual" else "laundry" if device.get("laundry_until") else "running"
    elif request and device.get("commanded"):
        state = "starting"
    elif reason:
        state = reason
    else:
        state = "idle"
    return state, {
        "request": request,
        "entity_id": device.get("entity_id"),
        "reason": reason,
        "target_humidity": device.get("target_humidity"),
        "requesting_rooms": device.get("requesting_rooms", []),
        "start_reason": device.get("start_reason"),
        "stop_reason": device.get("stop_reason"),
        "laundry_until": device.get("laundry_until"),
        "overdry_until": device.get("overdry_until"),
        "mold_night": device.get("mold_night", False),
        "min_run_until": device.get("min_run_until"),
        "min_off_until": device.get("min_off_until"),
        "mold_persistent": device.get("mold_persistent", False),
        "night_fan_unavailable": device.get("night_fan_unavailable", False),
        "night_fan_unverified": device.get("night_fan_unverified", False),
        "today": device.get("today"),
        "yesterday": device.get("yesterday"),
    }


class RoomMindDehumidifierStatusSensor(_RoomMindBaseSensor):
    """What the room's dehumidifier is doing, and why it is not running."""

    _attr_icon = "mdi:air-humidifier"
    # Usage counters change every minute of a run: keep them out of the recorder.
    _unrecorded_attributes = frozenset({"today", "yesterday", "overdry_until"})

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "dehumidifier_status", "Dehumidifier Status")

    def _status(self) -> tuple[str, dict[str, Any]] | None:
        room = self.coordinator.data.get("rooms", {}).get(self._area_id)
        return dehumidifier_status(room.get("dehumidifier")) if room else None

    @property
    def native_value(self) -> str | None:
        status = self._status()
        return status[0] if status else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        status = self._status()
        return status[1] if status else None


class RoomMindAdaptiveComfortSensor(_RoomMindBaseSensor):
    """K the heating target in force holds above the user's own; the estimate as attributes."""

    _attr_entity_registry_enabled_default = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfTemperature.KELVIN
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:sun-thermometer-outline"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "adaptive_comfort", "Adaptive Comfort Adjustment")

    def _estimate(self) -> dict[str, Any]:
        room = self.coordinator.data.get("rooms", {}).get(self._area_id) or {}
        return room.get("adaptive_comfort") or {}

    @property
    def native_value(self) -> float | None:
        return self._estimate().get("offset")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {key: value for key, value in self._estimate().items() if key != "offset"}


class RoomMindPowerSensor(_RoomMindBaseSensor):
    _data_key = "ac_power_w"
    _attr_native_unit_of_measurement = "W"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "power", "AC Power")


class RoomMindEnergyTodaySensor(_RoomMindBaseSensor):
    _data_key = "ac_energy_today_kwh"
    _attr_native_unit_of_measurement = "kWh"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "energy_today", "AC Energy Today")


class RoomMindPredictedPowerSensor(_RoomMindBaseSensor):
    _data_key = "predicted_power_w"
    _attr_native_unit_of_measurement = "W"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "predicted_power", "Predicted AC Power")


class RoomMindPredictedEnergySensor(_RoomMindBaseSensor):
    _data_key = "predicted_energy_1h_kwh"
    _attr_native_unit_of_measurement = "kWh"
    _attr_device_class = SensorDeviceClass.ENERGY

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "predicted_energy_1h", "Predicted AC Energy 1h")


class RoomMindPredictedEnergyConfidenceSensor(_RoomMindBaseSensor):
    """Reliability level of the learned one-hour AC energy forecast."""

    _data_key = "energy_prediction_confidence"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "predicted_energy_confidence", "Predicted AC Energy Confidence")


class RoomMindEnergyCostTodaySensor(_RoomMindBaseSensor):
    _data_key = "energy_cost_today_eur"
    _attr_native_unit_of_measurement = "EUR"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "energy_cost_today", "AC Cost Today")

    @property
    def last_reset(self) -> datetime:
        """The daily total restarts at local (HA timezone) midnight."""
        midnight: datetime = dt_util.start_of_local_day()
        return midnight


class RoomMindPredictedEnergyCostSensor(_RoomMindBaseSensor):
    _data_key = "predicted_energy_cost_1h_eur"
    _attr_native_unit_of_measurement = "EUR"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "predicted_energy_cost_1h", "Predicted AC Cost 1h")


class RoomMindACEfficiencySensor(_RoomMindBaseSensor):
    _data_key = "ac_efficiency_status"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "ac_efficiency", "AC Efficiency")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the comparable operating conditions behind the diagnosis."""
        room = self.coordinator.data.get("rooms", {}).get(self._area_id, {})
        return {
            "reason": room.get("ac_efficiency_reason"),
            "thermal_rate_c_per_h": room.get("ac_thermal_rate_c_per_h"),
            "outdoor_delta_c": room.get("ac_efficiency_outdoor_delta_c"),
            "target_delta_c": room.get("ac_efficiency_target_delta_c"),
            "learning_samples": room.get("ac_efficiency_samples", 0),
            "ac_efficiency_evidence": room.get("ac_efficiency_evidence"),
            "heating_recovery": room.get("heating_recovery"),
        }


class _GlobalSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _key: str

    def __init__(self, coordinator: RoomMindCoordinator, suffix: str, name: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{suffix}"
        self._attr_name = name
        self.entity_id = f"sensor.{DOMAIN}_{suffix}"

    @property
    def native_value(self) -> Any:
        return (self.coordinator.data or {}).get(self._key)


class RoomMindBoilerDemandSensor(_GlobalSensor):
    _key = "boiler_demand"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "boiler_demand", "Boiler Demand")


class RoomMindBoilerOpenValvesSensor(_GlobalSensor):
    """Valves that count as open, with the reason for each one that does not."""

    _key = "boiler_open_valves"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "boiler_open_valves", "Boiler Open Valves")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = (self.coordinator.data or {}).get("boiler_diagnostics") or {}
        return {key: value for key, value in info.items() if key != "open_valves"}


class RoomMindAvailablePowerSensor(_GlobalSensor):
    _key = "available_power"
    _attr_native_unit_of_measurement = "W"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "available_power", "Available Power")


class RoomMindReservedPowerSensor(_GlobalSensor):
    _key = "reserved_power"
    _attr_native_unit_of_measurement = "W"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "reserved_power", "Reserved Power")


class RoomMindOccupancyModeSensor(_GlobalSensor):
    """People at home, only pets, or nobody. Unknown while no person can be read."""

    _attr_translation_key = "occupancy_mode"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["home", "pets_only", "away"]
    _attr_icon = "mdi:home-account"
    # Counts down every cycle
    _unrecorded_attributes = frozenset({"activation_delay_remaining"})

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "occupancy_mode", "")
        del self._attr_name  # the translation names it

    @property
    def native_value(self) -> str | None:
        mode = self.coordinator.occupancy.status.mode
        return mode if mode in self._attr_options else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self.coordinator.occupancy.status
        starts = status.activation_at
        return {
            "people": status.people,
            "pets_uncertain": status.pets_uncertain,
            "vacation": status.vacation,
            "next_mode": status.next_mode if starts is not None else None,
            "activation_at": _iso(starts),
            "activation_delay_remaining": (
                None if starts is None else max(0, round(starts - dt_util.utcnow().timestamp()))
            ),
        }
