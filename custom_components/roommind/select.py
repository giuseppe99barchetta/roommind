"""Select platform for RoomMind configuration entities."""

from __future__ import annotations

import time

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import RoomMindCoordinator, _get_room_display_name
from .utils.area_utils import rooms_with_area
from .utils.device_utils import get_ac_eids
from .utils.heat_source_choice import FOLLOW_HOUSE, KEY, MODES, active_mode


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind configuration selects from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    coordinator.async_add_select_entities = async_add_entities

    entities: list[SelectEntity] = []
    for area_id, room in rooms_with_area(hass, store.get_rooms()).items():
        if get_ac_eids(room.get("devices", [])):
            entities.append(RoomMindDryEntityTypeSelect(coordinator, area_id))
            coordinator._dry_entity_type_select_areas.add(area_id)

    entities.append(RoomMindHeatSourceSelect(coordinator, None))
    for area_id, room in rooms_with_area(hass, store.get_rooms()).items():
        if room.get("devices") and not room.get("is_outdoor", False):
            entities.append(RoomMindHeatSourceSelect(coordinator, area_id))
            coordinator._heat_source_select_areas.add(area_id)

    async_add_entities(entities)


class RoomMindDryEntityTypeSelect(CoordinatorEntity, SelectEntity):
    """Choose how an AC's Dry mode is exposed by RoomMind."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:water-sync"
    _attr_translation_key = "dry_entity_type"
    _attr_options = ["humidifier", "switch"]

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        """Initialize the selector."""
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_translation_placeholders = {"room": _get_room_display_name(coordinator.hass, area_id)}
        self._attr_unique_id = f"{DOMAIN}_{area_id}_dry_entity_type"
        self.entity_id = f"select.{DOMAIN}_{area_id}_dry_entity_type"

    @property
    def current_option(self) -> str:
        """Return the representation selected for this room."""
        room = self.coordinator.hass.data[DOMAIN]["store"].get_room(self._area_id) or {}
        return str(room.get("dry_entity_type", "switch"))

    async def async_select_option(self, option: str) -> None:
        """Persist the selected representation and swap the endpoint."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room = await store.async_update_room(self._area_id, {"dry_entity_type": option})
        await self.coordinator._async_sync_dry_entity(self._area_id, room)
        await self.coordinator.async_request_refresh()


class RoomMindHeatSourceSelect(CoordinatorEntity, SelectEntity):
    """A person's heat source choice: for the whole house (no area) or for one room."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:heat-wave"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str | None) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        if area_id is None:
            self._attr_translation_key = "heat_source_choice"
            self._attr_options = list(MODES)
            self._attr_unique_id = f"{DOMAIN}_heat_source_choice"
            self.entity_id = f"select.{DOMAIN}_heat_source_choice"
        else:
            self._attr_translation_key = "room_heat_source_choice"
            self._attr_translation_placeholders = {"room": _get_room_display_name(coordinator.hass, area_id)}
            self._attr_options = [FOLLOW_HOUSE, *MODES]
            self._attr_unique_id = f"{DOMAIN}_{area_id}_heat_source_choice"
            self.entity_id = f"select.{DOMAIN}_{area_id}_heat_source_choice"

    def _entry(self) -> dict | None:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        holder = store.get_settings() if self._area_id is None else (store.get_room(self._area_id) or {})
        entry = holder.get(KEY)
        allowed = self.options
        return entry if active_mode(entry, time.time(), tuple(allowed)) is not None else None

    @property
    def current_option(self) -> str:
        entry = self._entry()
        if entry is None:
            return "auto" if self._area_id is None else FOLLOW_HOUSE
        return str(entry["mode"])

    @property
    def extra_state_attributes(self) -> dict:
        entry = self._entry()
        until = entry.get("until") if entry else None
        return {"until": dt_util.utc_from_timestamp(until).isoformat() if until else None}

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_heat_source(option, self._area_id)
