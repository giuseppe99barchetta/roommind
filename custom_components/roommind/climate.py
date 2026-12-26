"""Climate platform for RoomMind."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.climate import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    AUTO_OVERRIDE_HOURS,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DOMAIN,
    MAX_TARGET_TEMP,
    MIN_TARGET_TEMP,
    OVERRIDE_CUSTOM,
    TargetTemps,
    is_override_active,
)
from .control.mpc_controller import async_turn_off_climate, resolve_hvac_mode
from .coordinator import RoomMindCoordinator, _get_room_display_name
from .managers.adaptive_comfort_manager import adaptive_target_attributes
from .managers.power_budget_manager import read_loads
from .managers.room_climate import (
    RoomClimateCapabilities,
    _shared_ac_modes,
    capped_fan_mode,
    fan_mode_from_physical,
    fan_mode_to_physical,
    room_capabilities,
)
from .utils.area_utils import rooms_with_area
from .utils.climate_commands import async_climate_call, is_held
from .utils.device_utils import get_ac_eids, get_all_entity_ids, get_trv_eids, is_ac_type, is_compressor_active
from .utils.night_mode import apply_night_targets
from .utils.temp_utils import celsius_to_ha_temp, quantize_temperature_for_entity


def _create_room_climates(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[ClimateEntity]:
    """Create climate entities for a room."""
    # The canonical entity has a stable, concise entity ID.  The old override
    # endpoint remains disabled by default for existing automations.
    return [RoomMindClimate(coordinator, area_id)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind climate entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    coordinator.async_add_climate_entities = async_add_entities
    rooms = rooms_with_area(hass, store.get_rooms())
    entities: list[ClimateEntity] = []
    for area_id, room in rooms.items():
        if room.get("is_outdoor", False):
            continue
        entities.extend(_create_room_climates(coordinator, area_id))
        coordinator._climate_entity_areas.add(area_id)
    if entities:
        async_add_entities(entities)


class RoomMindOverrideClimate(CoordinatorEntity, ClimateEntity):
    """Climate entity for room override control."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:thermometer-alert"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TARGET_TEMP
    _attr_max_temp = MAX_TARGET_TEMP
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_override"
        self._attr_name = f"{_get_room_display_name(coordinator.hass, area_id)} Override"
        self.entity_id = f"climate.{DOMAIN}_{area_id}_override"

    def _room(self) -> dict | None:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room: dict | None = store.get_room(self._area_id)
        return room

    def _climate_mode(self) -> str:
        room = self._room()
        return room.get("climate_mode", "auto") if room else "auto"

    def _is_override_active(self) -> bool:
        room = self._room()
        if room is None:
            return False
        return is_override_active(room)

    @property
    def supported_features(self) -> ClimateEntityFeature:
        base = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        if self._climate_mode() == "auto":
            return base | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        return base | ClimateEntityFeature.TARGET_TEMPERATURE

    @property
    def hvac_modes(self) -> list[HVACMode]:
        mode = self._climate_mode()
        if mode == "auto":
            return [HVACMode.OFF, HVACMode.HEAT_COOL]
        if mode == "cool_only":
            return [HVACMode.OFF, HVACMode.COOL]
        return [HVACMode.OFF, HVACMode.HEAT]

    @property
    def hvac_mode(self) -> HVACMode:
        if not self._is_override_active():
            return HVACMode.OFF
        mode = self._climate_mode()
        if mode == "auto":
            return HVACMode.HEAT_COOL
        if mode == "cool_only":
            return HVACMode.COOL
        return HVACMode.HEAT

    @property
    def native_target_temperature(self) -> float | None:
        if not self._is_override_active():
            return None
        room = self._room() or {}
        if self._climate_mode() == "cool_only":
            val = room.get("override_cool")
        else:
            val = room.get("override_heat")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_target_temperature_low(self) -> float | None:
        if not self._is_override_active():
            return None
        val = (self._room() or {}).get("override_heat")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_target_temperature_high(self) -> float | None:
        if not self._is_override_active():
            return None
        val = (self._room() or {}).get("override_cool")
        return float(val) if isinstance(val, (int, float)) else None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the room's current temperature from coordinator data."""
        data = self.coordinator.data
        if not data:
            return None
        room_data = data.get("rooms", {}).get(self._area_id)
        if not room_data:
            return None
        val = room_data.get("current_temp")
        return float(val) if isinstance(val, (int, float)) else None

    # HA before 2026.11 reads the old names; a class providing both makes newer HA use native_*
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature
    target_temperature_low = native_target_temperature_low
    target_temperature_high = native_target_temperature_high

    @property
    def current_humidity(self) -> float | None:
        """Return the room's current relative humidity from coordinator data."""
        data = self.coordinator.data
        if not data:
            return None
        room_data = data.get("rooms", {}).get(self._area_id)
        if not room_data:
            return None
        val = room_data.get("current_humidity")
        return float(val) if isinstance(val, (int, float)) else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set override targets from range or single temperature."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        mode = self._climate_mode()
        low = kwargs.get(ATTR_TARGET_TEMP_LOW)
        high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
        single = kwargs.get(ATTR_TEMPERATURE)
        if low is not None or high is not None:
            heat, cool = low, high
        elif single is not None:
            room = self._room() or {}
            if mode == "cool_only":
                heat, cool = None, single
            elif mode == "heat_only":
                heat, cool = single, None
            else:
                # Auto: a bare `temperature` (legacy/external automation) must NOT
                # collapse to a single point (that is the cycling bug). Derive a
                # dead-band identically to the store migration.
                heat = single
                cool = max(single, room.get("comfort_cool", DEFAULT_COMFORT_COOL))
        else:
            return
        await store.async_update_room(
            self._area_id,
            {
                "override_heat": heat,
                "override_cool": cool,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM,
            },
        )
        self._prioritize_user_request()
        await self.coordinator.async_request_refresh()

    def _prioritize_user_request(self) -> None:
        """Put the room first if a user or HomeKit made this call. Automations have neither."""
        context = self._context
        if context is not None and (context.user_id is not None or context.id in self.coordinator.homekit_calls):
            self.coordinator.prioritize_manual_request(self._area_id)

    def _manual_activation_guard(self, mode: str) -> None:
        """Reject manual thermal activation when a hard safety blocks it."""
        if mode not in ("heat", "cool", "dry"):
            return

        room = self._room() or {}
        hass = self.coordinator.hass
        # A held AC is not started, so it needs no admission. The choice is still saved.
        acs = [eid for eid in get_ac_eids(room.get("devices", [])) if not is_held(eid)]
        if not acs:
            return
        store = hass.data[DOMAIN]["store"]
        settings = store.get_settings()

        compressor = self.coordinator._compressor_manager
        compressor.load_groups(settings.get("compressor_groups", []))
        # Before a first cycle after a restart: units already running hold their slots
        members = {eid for group in compressor.get_groups().values() for eid in group.members}
        compressor.seed_running({eid for eid in members if is_compressor_active(hass.states.get(eid))})
        # Only a check: the slot is taken when the start command goes out
        for entity_id in acs:
            if is_compressor_active(hass.states.get(entity_id)):
                continue
            if compressor.check_can_activate(entity_id):
                continue
            block = compressor.activation_block_reason(entity_id)
            if block == "max_active":
                raise ValueError(f"The compressor group already runs its most units at once, blocking {entity_id}")
            if block is not None:
                raise ValueError(f"Compressor minimum-off protection blocks {entity_id}")

        if not settings.get("power_budget_enabled", False):
            return

        budget = self.coordinator._power_budget_manager
        # Not a new cycle: the grants of one already under way must still count
        loads = read_loads(hass, self.coordinator._energy_manager, rooms_with_area(hass, store.get_rooms()))
        budget.refresh(hass, settings, **loads, one_at_a_time=self.coordinator.starts_one_at_a_time())
        if not budget.request_heat_pump(
            self._area_id,
            self.coordinator._ac_start_budget_w(
                self._area_id,
                {"heat": "heating", "cool": "cooling", "dry": "dry"}[mode],
                float(room.get("heat_pump_power_watts", 0) or 0),
            ),
            False,
        ):
            reason = budget.denial(self._area_id)
            raise ValueError(f"RoomMind power budget blocks this climate activation ({reason})")
        # The grant stays reserved until the cycle that sends the start takes it on

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Legacy override endpoint behaviour retained for automations."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        updates: dict[str, Any] | None
        if hvac_mode == HVACMode.OFF:
            updates = {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}
        elif not self._is_override_active():
            room = self._room() or {}
            mode = self._climate_mode()
            updates = {
                "override_heat": room.get("comfort_heat", DEFAULT_COMFORT_HEAT) if mode != "cool_only" else None,
                "override_cool": room.get("comfort_cool", DEFAULT_COMFORT_COOL) if mode != "heat_only" else None,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM,
            }
        else:
            updates = None
        if updates is not None:
            await store.async_update_room(self._area_id, updates)
            if hvac_mode != HVACMode.OFF:
                self._prioritize_user_request()
        await self.coordinator.async_request_refresh()


class RoomMindClimate(RoomMindOverrideClimate):
    """Canonical logical room climate; never aggregates physical target states."""

    _attr_entity_registry_enabled_default = True
    _attr_icon = "mdi:home-thermometer"
    _attr_translation_key = "room_climate"

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}"
        self._attr_name = _get_room_display_name(coordinator.hass, area_id)
        self.entity_id = f"climate.{DOMAIN}_{area_id}"

    def _capabilities(self) -> RoomClimateCapabilities:
        return room_capabilities(self.coordinator.hass, self._room() or {})

    def _physical_fan_modes(self) -> tuple[str, ...]:
        return _shared_ac_modes(self.coordinator.hass, self._room() or {}, "fan_modes")

    def _logical_targets(self) -> tuple[float, float]:
        room = self._room() or {}
        return (
            float(room.get("logical_heat_target", room.get("comfort_heat", DEFAULT_COMFORT_HEAT))),
            float(room.get("logical_cool_target", room.get("comfort_cool", DEFAULT_COMFORT_COOL))),
        )

    @property
    def hvac_modes(self) -> list[HVACMode]:
        return [HVACMode(mode) for mode in self._capabilities().hvac_modes]

    def _physical_ac_modes(self) -> tuple[str, ...]:
        modes: list[str] = []
        for entity_id in get_ac_eids((self._room() or {}).get("devices", [])):
            state = self.coordinator.hass.states.get(entity_id)
            if state is not None and state.state not in ("unknown", "unavailable"):
                modes.append(state.state)
        return tuple(modes)

    @property
    def hvac_mode(self) -> HVACMode:
        room = self._room() or {}
        selected = room.get("room_hvac_mode")
        # None is RoomMind's automatic control. Legacy builds stored it as
        # "auto"/"heat_cool".
        if selected in (None, "heat_cool"):
            selected = "auto"

        # FAN_ONLY and DRY are direct physical AC modes, not autonomous RoomMind
        # control states. A persisted value must never make an AC that is really
        # off look active after restart or an external power-off.
        if selected in ("fan_only", "dry"):
            return HVACMode(selected) if selected in self._physical_ac_modes() else HVACMode.OFF

        if selected in self._capabilities().hvac_modes:
            return HVACMode(selected)
        # A room without any controllable device can only be OFF.
        return self.hvac_modes[0]

    def _target_control_mode(self) -> HVACMode | None:
        """Return the thermal mode whose target should remain visible to clients."""
        room = self._room() or {}
        selected = room.get("room_hvac_mode")
        if selected in (None, "heat_cool"):
            selected = "auto"
        if selected in ("auto", "heat", "cool", "dry") and HVACMode(selected) in self.hvac_modes:
            return HVACMode(selected)

        last = room.get("room_last_hvac_mode")
        if last == "heat_cool":
            last = "auto"
        if last in ("auto", "heat", "cool", "dry") and HVACMode(last) in self.hvac_modes:
            return HVACMode(last)

        if HVACMode.AUTO in self.hvac_modes:
            return HVACMode.AUTO
        if HVACMode.COOL in self.hvac_modes:
            return HVACMode.COOL
        if HVACMode.HEAT in self.hvac_modes:
            return HVACMode.HEAT
        return None

    @property
    def supported_features(self) -> ClimateEntityFeature:
        caps = self._capabilities()
        features = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF

        # Capabilities must be stable across runtime state changes. HomeKit builds
        # its accessory characteristics from this bitmask when the accessory is
        # created, so dropping TARGET_TEMPERATURE while OFF/FAN_ONLY leaves a
        # permanently incomplete accessory until it is recreated.
        if any(mode in caps.hvac_modes for mode in ("auto", "heat", "cool", "dry")):
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        # Rooms that can heat and cool expose their comfort band in AUTO, so
        # HomeKit shows "keep between heat and cool" instead of "X - X".
        if "heat" in caps.hvac_modes and "cool" in caps.hvac_modes:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE

        # In AUTO RoomMind decides whether the AC runs at all. HomeKit marks a
        # thermostat's linked fan Active whenever the thermostat is not Off, so
        # exposing the fan there would show an idle AC as running.
        # Swing lives on the same HomeKit fan service, so it follows the fan.
        if self.hvac_mode not in (HVACMode.OFF, HVACMode.AUTO):
            if caps.fan_modes:
                features |= ClimateEntityFeature.FAN_MODE
            if caps.swing_modes:
                features |= ClimateEntityFeature.SWING_MODE
            if caps.swing_horizontal_modes:
                features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
        return features

    def _live(self) -> dict[str, Any]:
        live: dict[str, Any] = (self.coordinator.data or {}).get("rooms", {}).get(self._area_id, {})
        return live

    def _auto_targets(self, *, live: bool = True) -> tuple[float | None, float | None]:
        """Targets for AUTO, masked to the directions this room can serve.

        While AUTO is running these are the targets RoomMind is following right
        now (schedule, presence, overrides). Otherwise, or before the first
        update, the remembered logical targets are used.
        """
        heat: float | None
        cool: float | None
        heat, cool = self._logical_targets()
        if live:
            data = self._live()
            if data.get("heat_target") is not None or data.get("cool_target") is not None:
                heat, cool = data.get("heat_target"), data.get("cool_target")
        caps = self._capabilities().hvac_modes
        return (heat if "heat" in caps else None, cool if "cool" in caps else None)

    def _auto_display_target(self, *, live: bool = True) -> float | None:
        heat, cool = self._auto_targets(live=live)
        if heat is None or cool is None:
            value = heat if heat is not None else cool
            return float(value) if value is not None else None
        # Show the direction RoomMind is acting on; otherwise the nearer bound.
        commanded = self._live().get("commanded_mode") if live else None
        if commanded == "cooling":
            return float(cool)
        if commanded == "heating":
            return float(heat)
        current = self.current_temperature
        if current is not None and abs(current - cool) < abs(current - heat):
            return float(cool)
        return float(heat)

    @property
    def native_target_temperature(self) -> float | None:
        mode = self._target_control_mode()
        if mode is None:
            return None
        if mode == HVACMode.AUTO:
            return self._auto_display_target(live=self.hvac_mode == HVACMode.AUTO)
        heat, cool = self._logical_targets()
        return cool if mode in (HVACMode.COOL, HVACMode.DRY) else heat

    def _auto_band(self) -> tuple[float | None, float | None]:
        if self.hvac_mode != HVACMode.AUTO:
            return None, None
        heat, cool = self._auto_targets()
        if heat is None or cool is None:
            return None, None
        return float(heat), float(cool)

    @property
    def native_target_temperature_low(self) -> float | None:
        return self._auto_band()[0]

    @property
    def native_target_temperature_high(self) -> float | None:
        return self._auto_band()[1]

    # Re-bind: the base-class aliases point at the base properties
    target_temperature = native_target_temperature
    target_temperature_low = native_target_temperature_low
    target_temperature_high = native_target_temperature_high

    @property
    def hvac_action(self) -> Any:
        mode = self.hvac_mode
        if mode == HVACMode.OFF:
            return None
        if mode == HVACMode.DRY:
            from homeassistant.components.climate import HVACAction

            return HVACAction.DRYING
        if mode == HVACMode.FAN_ONLY:
            from homeassistant.components.climate import HVACAction

            return HVACAction.FAN
        live = self._live()
        from homeassistant.components.climate import HVACAction

        commanded = live.get("commanded_mode")
        if commanded == "heating" and live.get("boiler_wait"):
            # Heat requested, but valves stay closed until the boiler runs.
            return HVACAction.IDLE
        if commanded == "heating":
            return HVACAction.HEATING
        if commanded == "cooling":
            return HVACAction.COOLING
        return HVACAction.IDLE

    @property
    def fan_modes(self) -> list[str] | None:
        return list(self._capabilities().fan_modes) or None

    @property
    def fan_mode(self) -> str | None:
        room = self._room() or {}
        devices = room.get("devices", [])
        fan_mode = room.get("room_fan_mode")
        # On opt-in rooms, display the running physical speed rather than the
        # saved manual preference. A mixed multi-AC state has no single speed.
        if any(is_ac_type(d) and d.get("adaptive_heating_fan", False) for d in devices):
            states = [
                state
                for entity_id in get_ac_eids(devices)
                if (state := self.coordinator.hass.states.get(entity_id)) is not None
                and state.state not in ("off", "unknown", "unavailable")
            ]
            if states:
                observed = {
                    fan_mode_from_physical(tuple(state.attributes.get("fan_modes") or []), value)
                    for state in states
                    if (value := state.attributes.get("fan_mode"))
                }
                if len(observed) != 1 or any(not state.attributes.get("fan_mode") for state in states):
                    return None
                logical = observed.pop()
                return logical if logical in self._capabilities().fan_modes else None
        if fan_mode:
            fan_mode = fan_mode_from_physical(self._physical_fan_modes(), fan_mode)
        return fan_mode if fan_mode in self._capabilities().fan_modes else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose a saved fan setting that cannot apply in the current HVAC mode, and why
        Adaptive Thermal Comfort raised the target (only AUTO shows the live one)."""
        raised = adaptive_target_attributes(self._live()) if self.hvac_mode == HVACMode.AUTO else {}
        fan_mode = (self._room() or {}).get("room_fan_mode")
        if fan_mode:
            fan_mode = fan_mode_from_physical(self._physical_fan_modes(), fan_mode)
        if fan_mode and fan_mode not in self._capabilities().fan_modes:
            return {"fan_mode_unavailable": fan_mode, **raised}
        return {**raised}

    @property
    def swing_modes(self) -> list[str] | None:
        return list(self._capabilities().swing_modes) or None

    @property
    def swing_mode(self) -> str | None:
        return (self._room() or {}).get("room_swing_mode") or None

    @property
    def swing_horizontal_modes(self) -> list[str] | None:
        return list(self._capabilities().swing_horizontal_modes) or None

    @property
    def swing_horizontal_mode(self) -> str | None:
        return (self._room() or {}).get("room_swing_horizontal_mode") or None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        current_mode = self.hvac_mode
        inactive = current_mode in (HVACMode.OFF, HVACMode.FAN_ONLY)
        selected = self._target_control_mode() if inactive else current_mode
        if selected is None:
            raise ValueError("Room has no temperature-controllable HVAC mode")

        low, high, single = (
            kwargs.get(ATTR_TARGET_TEMP_LOW),
            kwargs.get(ATTR_TARGET_TEMP_HIGH),
            kwargs.get(ATTR_TEMPERATURE),
        )
        if selected == HVACMode.AUTO and not inactive:
            await self._async_set_auto_temperature(single, low, high)
            return

        heat, cool = self._logical_targets()
        if selected == HVACMode.AUTO:
            # Inactive room remembering AUTO: store the edit on the direction
            # the entity is showing, without waking anything.
            value = single if single is not None else (low if low is not None else high)
            if value is None:
                return
            shown_heat, shown_cool = self._auto_targets(live=False)
            if shown_heat is None or (
                shown_cool is not None and self._auto_display_target(live=False) == float(shown_cool)
            ):
                cool = float(value)
            else:
                heat = float(value)
        else:
            if single is None:
                single = high if selected in (HVACMode.COOL, HVACMode.DRY) else low
            if single is None:
                return
            if selected in (HVACMode.COOL, HVACMode.DRY):
                cool = float(single)
            else:
                heat = float(single)
        if cool < heat and selected not in (HVACMode.HEAT, HVACMode.AUTO):
            raise ValueError("Cooling target must be >= heating target")
        if cool < heat:
            cool = heat
        store = self.coordinator.hass.data[DOMAIN]["store"]
        if inactive:
            # OFF/FAN_ONLY still expose a usable setpoint to HA/HomeKit, but a
            # setpoint edit must never wake hardware or change the selected mode.
            await store.async_update_room(
                self._area_id,
                {
                    "logical_heat_target": heat,
                    "logical_cool_target": cool,
                },
            )
            await self.coordinator.async_request_refresh()
            return

        # Only setpoints go out: an AC that is off stays off, so no start needs admitting here
        mode = selected.value
        await store.async_update_room(
            self._area_id,
            {
                "logical_heat_target": heat,
                "logical_cool_target": cool,
                "room_hvac_mode": mode,
                **({"room_last_hvac_mode": mode} if mode in ("heat", "cool") else {}),
                "override_heat": heat if mode == "heat" else None,
                "override_cool": cool if mode == "cool" else None,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM,
            },
        )
        # A setpoint changed through the canonical entity is an explicit user
        # command (HA/HomeKit). Persisting it is not enough: forward it to the
        # physical device that is currently responsible for that direction.
        await self._async_apply_manual_temperature(selected, heat, cool)
        await self.coordinator.async_request_refresh()

    async def _async_set_auto_temperature(self, single: float | None, low: float | None, high: float | None) -> None:
        """A setpoint edit in AUTO is a temporary override, not a mode change.

        The room keeps RoomMind's automatic control and returns to its own
        targets after AUTO_OVERRIDE_HOURS. In rooms that can heat and cool the
        whole comfort band is shifted, so the dead band never collapses.
        """
        heat, cool = self._auto_targets()
        if low is not None or high is not None:
            new_heat = float(low) if low is not None and heat is not None else heat
            new_cool = float(high) if high is not None and cool is not None else cool
        elif single is not None:
            shown = self._auto_display_target()
            if shown is None:
                return
            delta = float(single) - shown
            new_heat = heat + delta if heat is not None else None
            new_cool = cool + delta if cool is not None else None
        else:
            return
        if new_heat is not None and new_cool is not None and new_cool < new_heat:
            raise ValueError("Cooling target must be >= heating target")
        # Live targets already include the night setback, and the control loop
        # applies it again on top of overrides: store pre-night values so the
        # setpoint the user picked is the one that takes effect.
        night = apply_night_targets(self._room() or {}, TargetTemps(heat=0.0, cool=0.0), dt_util.now())[0]
        if new_heat is not None and night.heat is not None:
            new_heat -= night.heat
        if new_cool is not None and night.cool is not None:
            new_cool -= night.cool
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(
            self._area_id,
            {
                "room_hvac_mode": None,
                "override_heat": new_heat,
                "override_cool": new_cool,
                "override_until": time.time() + AUTO_OVERRIDE_HOURS * 3600,
                "override_type": OVERRIDE_CUSTOM,
            },
        )
        self._prioritize_user_request()
        await self.coordinator.async_request_refresh()

    def _own_trvs(self, devices: list[dict]) -> list[str]:
        """The room's TRVs, without a support valve: the boiler manager closes that one once it is safe."""
        return [eid for eid in get_trv_eids(devices) if eid not in self.coordinator.support_valves]

    async def _async_apply_manual_temperature(self, selected: HVACMode, heat: float, cool: float) -> None:
        room = self._room() or {}
        devices = room.get("devices", [])
        hass = self.coordinator.hass
        acs = get_ac_eids(devices)
        trvs = self._own_trvs(devices)

        # AUTO edits are overrides handled by RoomMind's control loop.
        direction = selected.value

        refused: list[str] = []
        if direction == "heat":
            raw_target = celsius_to_ha_temp(hass, heat)
            for entity_id in trvs:
                target = quantize_temperature_for_entity(hass, entity_id, raw_target, fallback_step=0.5)
                await async_climate_call(
                    hass,
                    "set_temperature",
                    {"entity_id": entity_id, "temperature": target},
                    blocking=True,
                )
            for entity_id in acs:
                state = hass.states.get(entity_id)
                modes = state.attributes.get("hvac_modes", []) if state else []
                if resolve_hvac_mode("heat", modes) is not None:
                    target = quantize_temperature_for_entity(hass, entity_id, raw_target, fallback_step=1.0)
                    sent = await async_climate_call(
                        hass,
                        "set_temperature",
                        {"entity_id": entity_id, "temperature": target},
                        blocking=True,
                    )
                    if not sent:
                        refused.append(entity_id)
            self._raise_unsent_setpoints(refused)
            return

        if direction in ("cool", "dry"):
            raw_target = celsius_to_ha_temp(hass, cool)
            for entity_id in acs:
                target = quantize_temperature_for_entity(hass, entity_id, raw_target, fallback_step=1.0)
                await async_climate_call(
                    hass,
                    "set_temperature",
                    {"entity_id": entity_id, "temperature": target},
                    blocking=True,
                )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.HEAT_COOL and HVACMode.AUTO in self.hvac_modes:
            hvac_mode = HVACMode.AUTO
        if hvac_mode not in self.hvac_modes:
            raise ValueError(f"Unsupported room HVAC mode: {hvac_mode}")
        heat, cool = self._logical_targets()
        mode = hvac_mode.value
        room = self._room() or {}
        previous = room.get("room_hvac_mode")
        if previous in (None, "heat_cool"):
            previous = "auto"
        cleared = {"override_heat": None, "override_cool": None, "override_until": None, "override_type": None}
        updates: dict[str, Any]
        if mode == "auto":
            # RoomMind's own control: no stored mode, no pinned targets.
            updates = {"room_hvac_mode": None, "room_last_hvac_mode": "auto", "room_aux_return_mode": None, **cleared}
        elif mode in ("heat", "cool"):
            updates = {
                "room_hvac_mode": mode,
                "room_last_hvac_mode": mode,
                "room_aux_return_mode": None,
                "override_heat": heat if mode == "heat" else None,
                "override_cool": cool if mode == "cool" else None,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM,
            }
        elif mode == "off":
            updates = {"room_hvac_mode": "off", "room_aux_return_mode": None, **cleared}
            if previous in ("auto", "heat", "cool"):
                updates["room_last_hvac_mode"] = previous
        else:
            # DRY / FAN_ONLY are auxiliary AC states. Remember what the room was
            # doing so that switching the auxiliary entity off restores it,
            # instead of shutting the whole room down.
            updates = {"room_hvac_mode": mode, **cleared}
            if previous not in ("dry", "fan_only"):
                updates["room_aux_return_mode"] = previous
        # Explicit HEAT/COOL/OFF/FAN_ONLY/DRY are direct manual commands. AUTO
        # is different: it is permission for RoomMind to choose one direction,
        # so it must never directly switch both heating and cooling hardware on.
        # Validate hard safety before persisting a mode that cannot be applied.
        async with self.coordinator.async_manual_room_command(self._area_id):
            unsent: list[str] = []
            if mode != "auto":
                self._manual_activation_guard(mode)
                unsent = await self._async_apply_manual_hvac_mode(mode, heat, cool) or []
            await self.coordinator.hass.data[DOMAIN]["store"].async_update_room(self._area_id, updates)
            if mode != "off":
                await self._async_apply_stored_ac_options(defer_adaptive_fan=mode in ("auto", "heat"))
            # The mode went out and is saved; only a setpoint is missing
            self._raise_unsent_setpoints(unsent)
        if mode == "auto" and previous == "off":
            # Turned on. Other modes start the AC directly, or are refused and not saved.
            self._prioritize_user_request()
        await self.coordinator.async_request_refresh()

    async def async_exit_auxiliary_mode(self) -> None:
        """Leave DRY/FAN_ONLY and resume what the room was doing before."""
        target = (self._room() or {}).get("room_aux_return_mode") or "auto"
        try:
            mode = HVACMode(target)
        except ValueError:
            mode = HVACMode.AUTO
        if mode not in self.hvac_modes or mode in (HVACMode.DRY, HVACMode.FAN_ONLY):
            mode = HVACMode.AUTO if HVACMode.AUTO in self.hvac_modes else HVACMode.OFF
        if mode == HVACMode.AUTO:
            # AUTO never commands hardware, and the control loop sends nothing
            # while automation is disabled: end the auxiliary run explicitly so
            # the AC cannot keep drying/circulating behind an "off" entity.
            hass = self.coordinator.hass
            for entity_id in get_ac_eids((self._room() or {}).get("devices", [])):
                state = hass.states.get(entity_id)
                if state is not None and state.state in ("dry", "fan_only"):
                    await async_turn_off_climate(hass, entity_id, area_id=self._area_id)
                    self.coordinator._stop_member(entity_id)
        await self.async_set_hvac_mode(mode)

    async def _async_apply_manual_hvac_mode(self, mode: str, heat: float, cool: float) -> list[str]:
        room = self._room() or {}
        devices = room.get("devices", [])
        hass = self.coordinator.hass
        acs = get_ac_eids(devices)
        trvs = self._own_trvs(devices)

        if mode == "off":
            for entity_id in get_all_entity_ids(devices):
                if entity_id in self.coordinator.support_valves:
                    continue
                await async_turn_off_climate(hass, entity_id, area_id=self._area_id)
                self.coordinator._stop_member(entity_id)
            return []

        # TRVs only participate in heating-capable manual modes.
        if mode in ("heat", "heat_cool", "auto"):
            ha_heat = celsius_to_ha_temp(hass, heat)
            for entity_id in trvs:
                state = hass.states.get(entity_id)
                modes = state.attributes.get("hvac_modes", []) if state else []
                resolved = resolve_hvac_mode("heat", modes)
                if resolved is not None:
                    await async_climate_call(
                        hass,
                        "set_hvac_mode",
                        {"entity_id": entity_id, "hvac_mode": resolved},
                        blocking=True,
                    )
                    trv_target = quantize_temperature_for_entity(hass, entity_id, ha_heat, fallback_step=0.5)
                    await async_climate_call(
                        hass,
                        "set_temperature",
                        {"entity_id": entity_id, "temperature": trv_target},
                        blocking=True,
                    )
        else:
            for entity_id in trvs:
                await async_turn_off_climate(hass, entity_id, area_id=self._area_id)

        if not acs:
            return []
        compressor = self.coordinator._compressor_manager
        refused: list[str] = []
        for entity_id in acs:
            state = hass.states.get(entity_id)
            supported = state.attributes.get("hvac_modes", []) if state else []
            resolved = resolve_hvac_mode(mode, supported)
            if resolved is None:
                continue
            sent = await async_climate_call(
                hass,
                "set_hvac_mode",
                {"entity_id": entity_id, "hvac_mode": resolved},
                blocking=True,
            )
            if not sent and not is_held(entity_id):
                # Another start took the last slot or turn since the check: nothing is saved
                raise ValueError(f"The start of {entity_id} is not admitted now; try again in a few minutes")
            if mode in ("cool", "heat", "heat_cool", "auto"):
                data: dict[str, Any] = {"entity_id": entity_id}
                if mode in ("heat_cool", "auto") and state and state.attributes.get("target_temp_low") is not None:
                    data.update(
                        target_temp_low=quantize_temperature_for_entity(
                            hass, entity_id, celsius_to_ha_temp(hass, heat), fallback_step=1.0
                        ),
                        target_temp_high=quantize_temperature_for_entity(
                            hass, entity_id, celsius_to_ha_temp(hass, cool), fallback_step=1.0
                        ),
                    )
                else:
                    target = cool if mode == "cool" else heat
                    data["temperature"] = quantize_temperature_for_entity(
                        hass, entity_id, celsius_to_ha_temp(hass, target), fallback_step=1.0
                    )
                if not await async_climate_call(hass, "set_temperature", data, blocking=True):
                    refused.append(entity_id)
            if is_held(entity_id):  # The hold blocked the commands above
                continue
            if mode in ("heat", "cool", "dry"):
                compressor.update_member(entity_id, True)
            else:
                self.coordinator._stop_member(entity_id)
        return refused  # Setpoints refused at their command

    def _raise_unsent_setpoints(self, refused: list[str]) -> None:
        """A setpoint refused at its command (a paused unit would restart beside another start).

        Under control the next cycle sends the saved target again; otherwise the user is told.
        """
        room = self._room() or {}
        if self.coordinator._live_climate_control_active() and room.get("climate_control_enabled", True):
            return
        unsent = [eid for eid in refused if not is_held(eid)]
        if unsent:
            raise ValueError(f"The setpoint of {', '.join(unsent)} is not admitted now; try again in a few minutes")

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if fan_mode not in self._capabilities().fan_modes:
            raise ValueError(f"Unsupported fan mode: {fan_mode}")
        # The chosen speed holds over RoomMind's own speeds (adaptive, night, profile) for a while
        self.coordinator.hold_adaptive_fan(self._area_id)
        await self._set_ac_option(
            "room_fan_mode",
            "set_fan_mode",
            "fan_mode",
            fan_mode_to_physical(self._physical_fan_modes(), fan_mode),
        )
        await self.coordinator.async_request_refresh()

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if swing_mode not in self._capabilities().swing_modes:
            raise ValueError(f"Unsupported swing mode: {swing_mode}")
        if any(
            is_ac_type(d) and any(d.get(k) for k in ("heating_swing_mode", "cooling_swing_mode", "night_swing_mode"))
            for d in (self._room() or {}).get("devices", [])
        ):
            self.coordinator.hold_swing_policy(self._area_id)
        await self._set_ac_option("room_swing_mode", "set_swing_mode", "swing_mode", swing_mode)
        await self.coordinator.async_request_refresh()

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        if swing_horizontal_mode not in self._capabilities().swing_horizontal_modes:
            raise ValueError(f"Unsupported horizontal swing mode: {swing_horizontal_mode}")
        await self._set_ac_option(
            "room_swing_horizontal_mode", "set_swing_horizontal_mode", "swing_horizontal_mode", swing_horizontal_mode
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_turn_on(self, **kwargs: Any) -> None:
        room = self._room() or {}
        last = room.get("room_last_hvac_mode")
        if last == "heat_cool":
            last = "auto"
        try:
            preferred = HVACMode(last) if last else None
        except ValueError:
            preferred = None
        # Resume a *thermal* mode only. Auxiliary DRY/FAN_ONLY are AC states,
        # not something "turn on" should bring back (e.g. in winter).
        if preferred not in self.hvac_modes or preferred not in (HVACMode.AUTO, HVACMode.HEAT, HVACMode.COOL):
            preferred = (
                HVACMode.AUTO
                if HVACMode.AUTO in self.hvac_modes
                else next((mode for mode in self.hvac_modes if mode != HVACMode.OFF), HVACMode.OFF)
            )
        await self.async_set_hvac_mode(preferred)

    async def _async_apply_stored_ac_options(self, *, defer_adaptive_fan: bool = False) -> None:
        """Apply fan/swing settings that may have been edited while the room was off."""
        room = self._room() or {}
        acs = get_ac_eids(room.get("devices", []))
        if not acs:
            return
        options = (
            ("room_fan_mode", "set_fan_mode", "fan_mode", "fan_modes"),
            ("room_swing_mode", "set_swing_mode", "swing_mode", "swing_modes"),
            (
                "room_swing_horizontal_mode",
                "set_swing_horizontal_mode",
                "swing_horizontal_mode",
                "swing_horizontal_modes",
            ),
        )
        adaptive = {
            device["entity_id"]
            for device in room.get("devices", [])
            if is_ac_type(device) and (device.get("adaptive_heating_fan", False) or device.get("max_fan_mode"))
        }
        for key, service, service_key, supported_key in options:
            value = room.get(key)
            if not value:
                continue
            for entity_id in acs:
                if (
                    key == "room_fan_mode"
                    and defer_adaptive_fan
                    and entity_id in adaptive
                    and not self.coordinator.adaptive_fan_is_held(self._area_id)
                ):
                    continue  # Let the coordinator select the speed once after startup.
                state = self.coordinator.hass.states.get(entity_id)
                if state is None or value not in (state.attributes.get(supported_key) or []):
                    continue
                wanted: str | None = value
                if key == "room_fan_mode":
                    # Under the device's noise ceiling, as the coordinator re-sends it in heat and cool
                    device: dict = next((d for d in room.get("devices", []) if d.get("entity_id") == entity_id), {})
                    wanted = capped_fan_mode(
                        list(state.attributes.get("fan_modes") or []),
                        value,
                        device.get("max_fan_mode"),
                        state.attributes.get("fan_mode"),
                    )
                if not wanted or state.attributes.get(service_key) == wanted:
                    continue
                await async_climate_call(
                    self.coordinator.hass, service, {"entity_id": entity_id, service_key: wanted}, blocking=True
                )

    async def _set_ac_option(self, key: str, service: str, service_key: str, value: str) -> None:
        acs = get_ac_eids((self._room() or {}).get("devices", []))
        if not acs:
            raise ValueError("Room has no AC device")
        store = self.coordinator.hass.data[DOMAIN]["store"]
        async with self.coordinator.async_manual_room_command(self._area_id):
            await store.async_update_room(self._area_id, {key: value})
            if self.hvac_mode == HVACMode.OFF:
                return
            for entity_id in acs:
                state = self.coordinator.hass.states.get(entity_id)
                if state is not None and state.attributes.get(service_key) == value:
                    continue
                await async_climate_call(
                    self.coordinator.hass, service, {"entity_id": entity_id, service_key: value}, blocking=True
                )
