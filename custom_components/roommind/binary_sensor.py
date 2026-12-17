"""Binary sensor platform for RoomMind."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RoomMindCoordinator, _get_room_display_name, has_air_quality_sensor, has_indoor_ac
from .utils.area_utils import rooms_with_area


def _create_room_binary_sensors(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[BinarySensorEntity]:
    """Create binary sensor entities for a room."""
    return [RoomMindCoverPausedSensor(coordinator, area_id)]


def create_pet_binary_sensors(coordinator: RoomMindCoordinator) -> list[BinarySensorEntity]:
    """The Pet Comfort sensors that the settings ask for and that do not exist yet."""
    classes = (RoomMindPetsPresentSensor, RoomMindPetComfortActiveSensor)
    return [cls(coordinator) for cls in classes if coordinator.new_pet_entity(cls.suffix)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind binary sensor entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    coordinator.async_add_binary_sensor_entities = async_add_entities
    rooms = rooms_with_area(hass, store.get_rooms())
    entities: list[BinarySensorEntity] = []
    for area_id, room in rooms.items():
        if room.get("covers"):
            entities.extend(_create_room_binary_sensors(coordinator, area_id))
            coordinator._binary_sensor_entity_areas.add(area_id)
        if has_air_quality_sensor(room):
            entities.append(RoomMindAirQualitySensor(coordinator, area_id))
            coordinator._air_quality_entity_areas.add(area_id)
        if has_indoor_ac(room):
            entities.append(RoomMindEnergySuspendedSensor(coordinator, area_id))
            coordinator._energy_hold_entity_areas.add(area_id)
    entities.extend(
        [
            RoomMindBoilerActiveSensor(coordinator),
            RoomMindHydraulicPathSafeSensor(coordinator),
            RoomMindAiringRecommendedSensor(coordinator),
            *create_pet_binary_sensors(coordinator),
        ]
    )
    if entities:
        async_add_entities(entities)


class RoomMindCoverPausedSensor(CoordinatorEntity, BinarySensorEntity):
    """Binary sensor indicating if cover auto-control is paused by user override."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_cover_paused"
        self._attr_name = f"{_get_room_display_name(coordinator.hass, area_id)} Cover Paused"
        self._attr_icon = "mdi:hand-back-right"
        self.entity_id = f"binary_sensor.{DOMAIN}_{area_id}_cover_paused"

    @property
    def is_on(self) -> bool:
        """Return True if user override is active (auto-control paused)."""
        if self.coordinator.data is None:
            return False
        room = self.coordinator.data.get("rooms", {}).get(self._area_id)
        return bool(room.get("cover_auto_paused", False)) if room else False


class _GlobalBinarySensor(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    _key: str

    def __init__(self, coordinator: RoomMindCoordinator, suffix: str, name: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{suffix}"
        self._attr_name = name
        self.entity_id = f"binary_sensor.{DOMAIN}_{suffix}"

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get(self._key, False))


class RoomMindBoilerActiveSensor(_GlobalBinarySensor):
    _key = "boiler_active"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "boiler_active", "Boiler Active")


class RoomMindHydraulicPathSafeSensor(_GlobalBinarySensor):
    _key = "hydraulic_path_safe"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator, "hydraulic_path_safe", "Hydraulic Path Safe")


class _PetBinarySensor(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    suffix: str

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{self.suffix}"
        self._attr_translation_key = self.suffix
        self.entity_id = f"binary_sensor.{DOMAIN}_{self.suffix}"


class RoomMindPetsPresentSensor(_PetBinarySensor):
    """Whether RoomMind counts pets as at home."""

    suffix = "pets_present"
    _attr_icon = "mdi:paw"

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.occupancy.as_dict()["pets"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"uncertain": self.coordinator.occupancy.status.pets_uncertain}


class RoomMindPetComfortActiveSensor(_PetBinarySensor):
    """Whether the pet targets are in force."""

    suffix = "pet_comfort_active"
    _attr_icon = "mdi:home-thermometer-outline"

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.occupancy.status.pet_active)


class RoomMindAiringRecommendedSensor(CoordinatorEntity, BinarySensorEntity):
    """On when outdoor air is drier (g/m³) and opening windows would dry a humid room."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:window-open-variant"

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_airing_recommended"
        self._attr_name = "Airing Recommended"
        self.entity_id = f"binary_sensor.{DOMAIN}_airing_recommended"

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get("airing_rooms"))

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        rooms = data.get("rooms", {})
        return {
            "rooms": [_get_room_display_name(self.hass, area_id) for area_id in data.get("airing_rooms", [])],
            "outdoor_abs_humidity": data.get("outdoor_abs_humidity"),
            "indoor_abs_humidity": {
                _get_room_display_name(self.hass, area_id): room.get("indoor_abs_humidity")
                for area_id, room in rooms.items()
                if room.get("indoor_abs_humidity") is not None
            },
        }


class RoomMindAirQualitySensor(CoordinatorEntity, BinarySensorEntity):
    """On while the room's air is bad (CO2 or VOC past its threshold, #267), for own automations."""

    _attr_has_entity_name = True
    _attr_translation_key = "air_quality"
    _attr_icon = "mdi:molecule-co2"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_air_quality"
        self.entity_id = f"binary_sensor.{DOMAIN}_{area_id}_air_quality"
        self._attr_translation_placeholders = {"room": _get_room_display_name(coordinator.hass, area_id)}

    def _live(self) -> dict:
        live: dict = ((self.coordinator.data or {}).get("rooms") or {}).get(self._area_id) or {}
        return live

    @property
    def available(self) -> bool:
        """Unavailable while no air quality sensor delivers a reading."""
        live = self._live()
        return super().available and (live.get("co2") is not None or live.get("voc") is not None)

    @property
    def is_on(self) -> bool:
        return bool(self._live().get("air_quality_bad", False))

    @property
    def extra_state_attributes(self) -> dict:
        live = self._live()
        return {
            "co2": live.get("co2"),
            "voc": live.get("voc"),
            "reason": live.get("air_quality_reason"),
            "ventilation_active": live.get("air_ventilation_active", False),
        }


class RoomMindEnergySuspendedSensor(CoordinatorEntity, BinarySensorEntity):
    """On while an external hold keeps at least one AC of the room off. This is not a fault."""

    _attr_has_entity_name = True
    _attr_translation_key = "energy_suspended"
    _attr_icon = "mdi:power-plug-off"
    # These change often; everything else changes only with an event.
    _unrecorded_attributes = frozenset({"requested_power", "available_power"})

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_energy_suspended"
        self.entity_id = f"binary_sensor.{DOMAIN}_{area_id}_energy_suspended"
        self._attr_translation_placeholders = {"room": _get_room_display_name(coordinator.hass, area_id)}

    @property
    def is_on(self) -> bool:
        # Live, so it changes together with the action and not a cycle later
        return bool(self.coordinator.room_hold_status(self._area_id))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        live = (data.get("rooms") or {}).get(self._area_id) or {}
        devices = self.coordinator.room_hold_status(self._area_id)
        blocked_by = []
        if live.get("requested_mode", "idle") != "idle":
            reasons = {
                "energy_hold": devices,
                "window": live.get("window_open"),
                "forced_off": live.get("force_off"),
                "power_budget": live.get("power_budget_blocked") or live.get("power_budget_reason"),
                "compressor_min_off": live.get("compressor_protection_reason") == "min_off",
            }
            blocked_by = [reason for reason, active in reasons.items() if active]
        return {
            "devices": devices,
            "blocked_by": blocked_by,
            "requested_mode": live.get("requested_mode"),
            "requested_power": live.get("requested_power"),
            "available_power": data.get("available_power"),
        }
