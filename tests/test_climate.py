"""Tests for RoomMind climate platform."""

from __future__ import annotations

import time
from contextlib import nullcontext
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import ClimateEntityFeature, HVACAction, HVACMode

from custom_components.roommind.climate import (
    RoomMindClimate,
    RoomMindOverrideClimate,
    _create_room_climates,
    async_setup_entry,
)
from custom_components.roommind.const import (
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DOMAIN,
    OVERRIDE_CUSTOM,
)
from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager
from custom_components.roommind.managers.energy_manager import EnergyManager
from custom_components.roommind.managers.power_budget_manager import PowerBudgetManager


@pytest.fixture
def mock_coordinator():
    coordinator = MagicMock()
    coordinator.hass = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_manual_room_command.side_effect = lambda _area_id: nullcontext()
    store = MagicMock()
    coordinator.hass.data = {DOMAIN: {"store": store}}
    coordinator.data = {}
    return coordinator, store


def _active_auto_room(**overrides):
    room = {
        "climate_mode": "auto",
        "override_heat": 21.0,
        "override_cool": 24.0,
        "override_until": None,
        "override_type": "custom",
    }
    room.update(overrides)
    return room


def test_create_room_climates(mock_coordinator):
    """Factory creates exactly one climate entity per room."""
    coordinator, _ = mock_coordinator
    climates = _create_room_climates(coordinator, "living_room")
    assert len(climates) == 1
    assert isinstance(climates[0], RoomMindClimate)


@pytest.mark.asyncio
async def test_setup_skips_outdoor_room(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator._climate_entity_areas = set()
    store.get_rooms.return_value = {
        "living_room": {"is_outdoor": False},
        "terrace": {"is_outdoor": True},
    }
    coordinator.hass.data[DOMAIN]["entry"] = coordinator
    entry = MagicMock(entry_id="entry")
    add_entities = MagicMock()

    await async_setup_entry(coordinator.hass, entry, add_entities)

    created = add_entities.call_args.args[0]
    assert [entity._area_id for entity in created] == ["living_room"]
    assert coordinator._climate_entity_areas == {"living_room"}


def _canonical_room(devices, **overrides):
    room = {
        "devices": devices,
        "logical_heat_target": 21.0,
        "logical_cool_target": 26.0,
        "room_hvac_mode": "cool",
    }
    room.update(overrides)
    return room


def test_manual_ac_start_uses_learned_cooling_peak_without_manual_watts(mock_coordinator):
    """Manual AC activation follows the same per-mode learner as MPC."""
    coordinator, store = mock_coordinator
    room = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], heat_pump_power_watts=0)
    store.get_room.return_value = room
    store.get_rooms.return_value = {"living_room": room}
    store.get_settings.return_value = {
        "power_budget_enabled": True,
        "power_sensor": "sensor.house",
        "power_sensor_mode": "consumption",
        "power_budget_max_watts": 3300,
        "power_budget_reserve_watts": 200,
    }
    coordinator.hass.states.get.side_effect = {"climate.ac": MagicMock(state="off", attributes={})}.get
    coordinator._energy_manager = EnergyManager(coordinator.hass)
    coordinator._energy_manager.bootstrap(
        "living_room",
        [{"timestamp": 1_700_000_000 + n * 60, "energy_mode": "cooling", "ac_power_w": 400} for n in range(6)],
    )
    coordinator._power_budget_manager = PowerBudgetManager()
    # The guard asks the coordinator for a start's estimate; without peers that is the learned one
    coordinator._ac_start_budget_w.side_effect = coordinator._energy_manager.budget_power_w
    entity = RoomMindClimate(coordinator, "living_room")

    with patch("custom_components.roommind.managers.power_budget_manager.read_sensor_value", return_value=2000):
        entity._manual_activation_guard("cool")  # 1100 W free, learned request 520 W
        coordinator._power_budget_manager.end_cycle()  # Validated only: its cycle sends it
        with pytest.raises(ValueError, match="power budget"):
            entity._manual_activation_guard("heat")  # No heating samples or manual fallback


def test_canonical_mixed_room_capabilities_and_logical_cooling_target(mock_coordinator):
    """TRV frost targets cannot affect the canonical cooling target."""
    coordinator, store = mock_coordinator
    ac = MagicMock(
        state="cool",
        attributes={"hvac_modes": ["off", "heat", "cool", "dry", "fan_only"], "fan_modes": ["low", "high"]},
    )
    trv = MagicMock(state="off", attributes={"temperature": 7.0, "hvac_modes": ["off", "heat"]})
    device_states = {"climate.ac": ac, "climate.trv": trv}
    coordinator.hass.states.get.side_effect = device_states.get
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}, {"entity_id": "climate.trv", "type": "trv"}]
    )
    entity = RoomMindClimate(coordinator, "living_room")
    assert {mode.value for mode in entity.hvac_modes} == {"off", "heat", "cool", "auto", "dry", "fan_only"}
    assert entity.hvac_mode == HVACMode.COOL
    assert entity.target_temperature == 26.0
    assert entity.fan_modes == ["low", "high"]
    assert entity.supported_features & ClimateEntityFeature.FAN_MODE


def test_canonical_multi_ac_uses_only_shared_fan_modes(mock_coordinator):
    """A room never exposes a fan mode that one of its ACs cannot accept."""
    coordinator, store = mock_coordinator
    states = {
        "climate.ac_1": MagicMock(
            state="fan_only",
            attributes={"hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["auto", "low", "high"]},
        ),
        "climate.ac_2": MagicMock(
            state="fan_only",
            attributes={"hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["low", "medium", "high"]},
        ),
    }
    coordinator.hass.states.get.side_effect = states.get
    store.get_room.return_value = _canonical_room(
        [
            {"entity_id": "climate.ac_1", "type": "ac"},
            {"entity_id": "climate.ac_2", "type": "ac"},
        ],
        room_fan_mode="auto",
    )

    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.fan_modes == ["low", "high"]
    assert entity.fan_mode is None
    assert entity.extra_state_attributes == {"fan_mode_unavailable": "auto"}


@pytest.mark.asyncio
async def test_canonical_inverted_ultra_fan_modes_are_named_and_forwarded_correctly(mock_coordinator):
    """Controller-specific ultra modes are exposed in physical speed order."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="off", room_fan_mode="ultra_high"
    )
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="off",
        attributes={
            "hvac_modes": ["off", "cool", "fan_only"],
            "fan_modes": ["ultra_high", "low", "high", "medium", "ultra_low"],
        },
    )
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.fan_modes == ["quiet", "low", "medium", "high", "turbo"]
    assert entity.fan_mode == "quiet"

    await entity.async_set_fan_mode("turbo")

    store.async_update_room.assert_awaited_once_with("living_room", {"room_fan_mode": "ultra_low"})


def test_canonical_fan_only_and_off_keep_last_temperature_target(mock_coordinator):
    """Inactive modes keep a stable thermal target for HA/HomeKit clients."""
    coordinator, store = mock_coordinator
    ac = MagicMock(
        state="fan_only",
        attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"]},
    )
    coordinator.hass.states.get.return_value = ac
    room = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        logical_heat_target=19.3,
        logical_cool_target=26.0,
        room_hvac_mode="fan_only",
    )
    store.get_room.return_value = room
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.target_temperature == 26.0

    room["room_hvac_mode"] = "off"
    assert entity.target_temperature == 26.0

    room["room_hvac_mode"] = "cool"
    assert entity.target_temperature == 26.0


def test_canonical_fan_only_keeps_stable_temperature_feature(mock_coordinator):
    coordinator, store = mock_coordinator
    ac = MagicMock(
        state="fan_only",
        attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"], "fan_modes": ["low", "high"]},
    )
    coordinator.hass.states.get.return_value = ac
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="fan_only",
        logical_heat_target=19.3,
        logical_cool_target=26.0,
    )
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.target_temperature == 26.0
    assert entity.target_temperature_low is None
    assert entity.target_temperature_high is None
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert not entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    assert entity.supported_features & ClimateEntityFeature.FAN_MODE


def test_canonical_mode_specific_temperature_features(mock_coordinator):
    coordinator, store = mock_coordinator
    ac = MagicMock(
        state="cool",
        attributes={"hvac_modes": ["off", "heat", "cool", "heat_cool", "dry", "fan_only"]},
    )
    coordinator.hass.states.get.return_value = ac

    for mode in ("heat", "cool", "dry"):
        ac.state = "dry" if mode == "dry" else "cool"
        store.get_room.return_value = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode=mode)
        entity = RoomMindClimate(coordinator, "living_room")
        assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
        assert entity.target_temperature_low is None
        assert entity.target_temperature_high is None

    store.get_room.return_value = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="auto")
    entity = RoomMindClimate(coordinator, "living_room")
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    # AUTO shows one real target (no live data yet: the heating bound), not a midpoint,
    # plus the comfort band for HomeKit's "keep between".
    assert entity.target_temperature == 21.0
    assert entity.target_temperature_low == 21.0
    assert entity.target_temperature_high == 26.0
    # RoomMind decides whether the AC runs in AUTO: no fan control there.
    ac.attributes["fan_modes"] = ["low", "high"]
    ac.attributes["swing_modes"] = ["off", "vertical"]
    assert not entity.supported_features & ClimateEntityFeature.FAN_MODE
    assert not entity.supported_features & ClimateEntityFeature.SWING_MODE


@pytest.mark.asyncio
async def test_canonical_fan_only_temperature_change_is_stored_without_waking_ac(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="fan_only",
        attributes={"hvac_modes": ["off", "cool", "fan_only"]},
    )
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="fan_only"
    )
    store.async_update_room = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")

    await entity.async_set_temperature(temperature=23.0)

    store.async_update_room.assert_awaited_once_with(
        "living_room", {"logical_heat_target": 21.0, "logical_cool_target": 23.0}
    )
    coordinator.hass.services.async_call.assert_not_called()


def test_canonical_trv_only_does_not_expose_ac_modes(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.trv", "type": "trv"}], room_hvac_mode="heat")
    coordinator.hass.states.get.return_value = MagicMock(state="heat", attributes={"hvac_modes": ["off", "heat"]})
    assert [mode.value for mode in RoomMindClimate(coordinator, "living_room").hvac_modes] == ["off", "auto", "heat"]


def test_unique_id_and_entity_id(mock_coordinator):
    """Climate entity has correct unique_id and entity_id."""
    coordinator, _ = mock_coordinator
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.unique_id == "roommind_living_room_override"
    assert entity.entity_id == "climate.roommind_living_room_override"


def test_hvac_mode_off_when_no_override(mock_coordinator):
    """hvac_mode returns OFF when no override is set."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {
        "override_heat": None,
        "override_cool": None,
        "override_until": None,
        "override_type": None,
    }
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.OFF


def test_hvac_mode_heat_cool_when_permanent_override(mock_coordinator):
    """hvac_mode returns HEAT_COOL when permanent override is active in auto mode."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.HEAT_COOL


def test_hvac_mode_heat_cool_when_timed_override_active(mock_coordinator):
    """hvac_mode returns HEAT_COOL when timed override is still active."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(override_until=time.time() + 3600, override_type="boost")
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.HEAT_COOL


def test_hvac_mode_off_when_timed_override_expired(mock_coordinator):
    """hvac_mode returns OFF when timed override has expired."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(override_until=time.time() - 100, override_type="boost")
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.OFF


def test_hvac_mode_heat_when_heat_only(mock_coordinator):
    """hvac_mode returns HEAT for active override in heat_only room."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(climate_mode="heat_only", override_cool=None)
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.HEAT


def test_hvac_mode_cool_when_cool_only(mock_coordinator):
    """hvac_mode returns COOL for active override in cool_only room."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(climate_mode="cool_only", override_heat=None)
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_mode == HVACMode.COOL


def test_override_entity_auto_reports_range(mock_coordinator):
    """Auto mode exposes HEAT_COOL with range support and low/high targets."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert HVACMode.HEAT_COOL in entity.hvac_modes
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    assert not entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert entity.target_temperature_low == 21.0
    assert entity.target_temperature_high == 24.0


def test_override_entity_heat_only_single_target(mock_coordinator):
    """heat_only mode exposes single-target HEAT with override_heat value."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(climate_mode="heat_only", override_cool=None)
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_modes == [HVACMode.OFF, HVACMode.HEAT]
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert not entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    assert entity.target_temperature == 21.0


def test_override_entity_cool_only_single_target(mock_coordinator):
    """cool_only mode exposes single-target COOL with override_cool value."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(climate_mode="cool_only", override_heat=None)
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.hvac_modes == [HVACMode.OFF, HVACMode.COOL]
    assert entity.target_temperature == 24.0


def test_target_temperatures_none_when_no_override(mock_coordinator):
    """All target properties return None when no override is active."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {
        "climate_mode": "auto",
        "override_heat": None,
        "override_cool": None,
        "override_until": None,
        "override_type": None,
    }
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.target_temperature is None
    assert entity.target_temperature_low is None
    assert entity.target_temperature_high is None


def test_current_humidity_from_coordinator_data(mock_coordinator):
    """current_humidity reads the room humidity from coordinator data."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"override_heat": None, "override_cool": None}
    coordinator.data = {"rooms": {"living_room": {"current_humidity": 58.7}}}
    entity = RoomMindClimate(coordinator, "living_room")
    assert entity.current_humidity == 58.7


def test_current_humidity_missing_or_invalid_returns_none(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"override_heat": None, "override_cool": None}
    entity = RoomMindClimate(coordinator, "living_room")

    coordinator.data = {"rooms": {"living_room": {}}}
    assert entity.current_humidity is None

    coordinator.data = {"rooms": {"living_room": {"current_humidity": "unknown"}}}
    assert entity.current_humidity is None


def test_current_temperature_from_coordinator_data(mock_coordinator):
    """current_temperature reads from coordinator.data."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"override_heat": None, "override_cool": None}
    coordinator.data = {"rooms": {"living_room": {"current_temp": 20.5}}}
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.current_temperature == 20.5


def test_current_temperature_none_when_no_data(mock_coordinator):
    """current_temperature returns None when coordinator has no data."""
    coordinator, store = mock_coordinator
    coordinator.data = None
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.current_temperature is None


def test_current_temperature_none_when_room_not_in_data(mock_coordinator):
    """current_temperature returns None when room not in coordinator data."""
    coordinator, store = mock_coordinator
    coordinator.data = {"rooms": {"other_room": {"current_temp": 20.0}}}
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    assert entity.current_temperature is None


@pytest.mark.asyncio
async def test_override_entity_set_range_writes_split(mock_coordinator):
    """Setting low/high in auto mode writes split override_heat/override_cool."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "auto"}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature(target_temp_low=20.0, target_temp_high=25.0)
    store.async_update_room.assert_awaited_once_with(
        "living_room",
        {
            "override_heat": 20.0,
            "override_cool": 25.0,
            "override_until": None,
            "override_type": OVERRIDE_CUSTOM,
        },
    )
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_single_temperature_auto_derives_dead_band(mock_coordinator):
    """Bare temperature in auto mode derives a dead-band from comfort_cool."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "auto", "comfort_cool": 24.0}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature(temperature=22.0)
    store.async_update_room.assert_awaited_once_with(
        "living_room",
        {
            "override_heat": 22.0,
            "override_cool": 24.0,
            "override_until": None,
            "override_type": OVERRIDE_CUSTOM,
        },
    )


@pytest.mark.asyncio
async def test_set_single_temperature_auto_above_comfort_cool(mock_coordinator):
    """Bare temperature above comfort_cool collapses band to the higher value."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "auto", "comfort_cool": 24.0}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature(temperature=26.0)
    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] == 26.0
    assert written["override_cool"] == 26.0


@pytest.mark.asyncio
async def test_set_single_temperature_heat_only(mock_coordinator):
    """Bare temperature in heat_only mode writes heat target only."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "heat_only"}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature(temperature=22.0)
    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] == 22.0
    assert written["override_cool"] is None


@pytest.mark.asyncio
async def test_set_single_temperature_cool_only(mock_coordinator):
    """Bare temperature in cool_only mode writes cool target only."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "cool_only"}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature(temperature=23.0)
    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] is None
    assert written["override_cool"] == 23.0


@pytest.mark.asyncio
async def test_set_temperature_no_temp_kwarg(mock_coordinator):
    """set_temperature does nothing when no temperature kwargs are given."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {"climate_mode": "auto"}
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_temperature()
    store.async_update_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_hvac_mode_off_clears_override(mock_coordinator):
    """Setting hvac_mode to OFF clears override and refreshes."""
    coordinator, store = mock_coordinator
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_hvac_mode(HVACMode.OFF)
    store.async_update_room.assert_awaited_once_with(
        "living_room",
        {
            "override_heat": None,
            "override_cool": None,
            "override_until": None,
            "override_type": None,
        },
    )
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_hvac_mode_heat_cool_activates_with_comfort_defaults(mock_coordinator):
    """Setting HEAT_COOL without active override activates with comfort targets."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {
        "climate_mode": "auto",
        "override_heat": None,
        "override_cool": None,
        "override_until": None,
        "override_type": None,
    }
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_hvac_mode(HVACMode.HEAT_COOL)
    store.async_update_room.assert_awaited_once_with(
        "living_room",
        {
            "override_heat": DEFAULT_COMFORT_HEAT,
            "override_cool": DEFAULT_COMFORT_COOL,
            "override_until": None,
            "override_type": OVERRIDE_CUSTOM,
        },
    )
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_hvac_mode_heat_activates_heat_only(mock_coordinator):
    """Setting HEAT in heat_only room activates heat target only."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {
        "climate_mode": "heat_only",
        "comfort_heat": 22.0,
        "override_heat": None,
        "override_cool": None,
    }
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_hvac_mode(HVACMode.HEAT)
    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] == 22.0
    assert written["override_cool"] is None


@pytest.mark.asyncio
async def test_set_hvac_mode_cool_activates_cool_only(mock_coordinator):
    """Setting COOL in cool_only room activates cool target only."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = {
        "climate_mode": "cool_only",
        "comfort_cool": 25.0,
        "override_heat": None,
        "override_cool": None,
    }
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_hvac_mode(HVACMode.COOL)
    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] is None
    assert written["override_cool"] == 25.0


@pytest.mark.asyncio
async def test_set_hvac_mode_noop_when_override_exists(mock_coordinator):
    """Setting a non-OFF mode does not update store if override already active."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _active_auto_room(override_heat=23.0, override_cool=25.0)
    store.async_update_room = AsyncMock()
    entity = RoomMindOverrideClimate(coordinator, "living_room")
    await entity.async_set_hvac_mode(HVACMode.HEAT_COOL)
    store.async_update_room.assert_not_awaited()
    coordinator.async_request_refresh.assert_awaited_once()


def test_hvac_mode_off_when_room_missing(mock_coordinator):
    """hvac_mode returns OFF when room doesn't exist in store."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = None
    entity = RoomMindOverrideClimate(coordinator, "nonexistent")
    assert entity.hvac_mode == HVACMode.OFF


@pytest.mark.asyncio
async def test_async_setup_entry_creates_entities_for_all_rooms():
    """async_setup_entry creates climate entities for all rooms."""
    coordinator = MagicMock()
    coordinator._climate_entity_areas = set()

    store = MagicMock()
    store.get_rooms.return_value = {
        "living_room": {"thermostats": ["climate.living"]},
        "bedroom": {},
    }

    entry = MagicMock()
    entry.entry_id = "test_entry"

    hass = MagicMock()
    hass.data = {DOMAIN: {entry.entry_id: coordinator, "store": store}}

    async_add_entities = MagicMock()

    await async_setup_entry(hass, entry, async_add_entities)

    assert coordinator.async_add_climate_entities is async_add_entities
    async_add_entities.assert_called_once()
    entities = async_add_entities.call_args[0][0]
    assert len(entities) == 2
    assert all(isinstance(e, RoomMindClimate) for e in entities)
    assert "living_room" in coordinator._climate_entity_areas
    assert "bedroom" in coordinator._climate_entity_areas


@pytest.mark.asyncio
async def test_async_setup_entry_no_rooms():
    """async_setup_entry does not call async_add_entities when no rooms exist."""
    coordinator = MagicMock()
    coordinator._climate_entity_areas = set()

    store = MagicMock()
    store.get_rooms.return_value = {}

    entry = MagicMock()
    entry.entry_id = "test_entry"

    hass = MagicMock()
    hass.data = {DOMAIN: {entry.entry_id: coordinator, "store": store}}

    async_add_entities = MagicMock()

    await async_setup_entry(hass, entry, async_add_entities)

    async_add_entities.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("global_enabled,room_enabled", [(False, True), (True, False), (False, False)])
async def test_canonical_manual_fan_only_bypasses_automation_switches(mock_coordinator, global_enabled, room_enabled):
    """Explicit fan-only commands remain manual even when automation is disabled."""
    coordinator, store = mock_coordinator
    room = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        climate_control_enabled=room_enabled,
    )
    store.get_room.return_value = room
    store.get_settings.return_value = {"climate_control_active": global_enabled}
    store.async_update_room = AsyncMock()
    physical = MagicMock(state="off", attributes={"hvac_modes": ["off", "cool", "fan_only"]})
    coordinator.hass.states.get.return_value = physical

    async def apply_service(_domain, service, data, **_kwargs):
        if service == "set_hvac_mode":
            physical.state = data["hvac_mode"]

    coordinator.hass.services.async_call = AsyncMock(side_effect=apply_service)

    await RoomMindClimate(coordinator, "living_room").async_set_hvac_mode(HVACMode.FAN_ONLY)

    coordinator.hass.services.async_call.assert_any_await(
        "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "fan_only"}, blocking=True
    )
    assert physical.state == "fan_only"


@pytest.mark.asyncio
async def test_canonical_manual_fan_only_to_dry_with_automation_disabled(mock_coordinator):
    """A manual auxiliary transition is forwarded without an intermediate OFF."""
    coordinator, store = mock_coordinator
    room = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="fan_only",
        climate_control_enabled=True,
    )
    store.get_room.return_value = room
    store.get_settings.return_value = {"climate_control_active": False}
    store.async_update_room = AsyncMock(side_effect=lambda _area_id, updates: room.update(updates))
    physical = MagicMock(
        state="fan_only",
        attributes={"hvac_modes": ["off", "cool", "heat", "dry", "fan_only", "auto"]},
    )
    coordinator.hass.states.get.return_value = physical

    async def apply_service(_domain, service, data, **_kwargs):
        if service == "set_hvac_mode":
            physical.state = data["hvac_mode"]

    coordinator.hass.services.async_call = AsyncMock(side_effect=apply_service)

    await RoomMindClimate(coordinator, "living_room").async_set_hvac_mode(HVACMode.DRY)

    assert physical.state == "dry"
    hvac_modes = [call.args[2]["hvac_mode"] for call in coordinator.hass.services.async_call.await_args_list]
    assert hvac_modes == ["dry"]


@pytest.mark.asyncio
async def test_real_off_still_starts_compressor_minimum_off_lockout(mock_coordinator):
    """The race fix must not weaken a real dry -> off -> dry lockout."""
    coordinator, store = mock_coordinator
    room = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="dry",
    )
    store.get_room.return_value = room
    store.get_settings.return_value = {
        "compressor_groups": [
            {
                "id": "acs",
                "name": "ACs",
                "members": ["climate.ac"],
                "min_run_minutes": 15,
                "min_off_minutes": 5,
            }
        ]
    }
    store.async_update_room = AsyncMock(side_effect=lambda _area_id, updates: room.update(updates))
    coordinator._compressor_manager = CompressorGroupManager()
    coordinator._compressor_manager.load_groups(store.get_settings()["compressor_groups"])
    coordinator._compressor_manager.update_member("climate.ac", True)
    physical = MagicMock(
        state="dry",
        attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"], "min_temp": 16},
    )
    coordinator.hass.states.get.return_value = physical

    async def apply_service(_domain, service, data, **_kwargs):
        if service == "set_hvac_mode":
            physical.state = data["hvac_mode"]

    coordinator.hass.services.async_call = AsyncMock(side_effect=apply_service)
    # The device shows off right away: the stop is confirmed
    coordinator._stop_member = lambda eid: coordinator._compressor_manager.stop_member(eid, physical.state == "off")
    entity = RoomMindClimate(coordinator, "living_room")

    await entity.async_set_hvac_mode(HVACMode.OFF)
    with pytest.raises(ValueError, match="minimum-off protection"):
        await entity.async_set_hvac_mode(HVACMode.DRY)

    hvac_modes = [
        call.args[2]["hvac_mode"]
        for call in coordinator.hass.services.async_call.await_args_list
        if call.args[1] == "set_hvac_mode"
    ]
    assert hvac_modes == ["off"]


@pytest.mark.asyncio
async def test_canonical_manual_cool_bypasses_global_automation_switch(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        climate_control_enabled=False,
    )
    store.get_settings.return_value = {"climate_control_active": False}
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="off", attributes={"hvac_modes": ["off", "cool", "fan_only"]}
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_hvac_mode(HVACMode.COOL)

    coordinator.hass.services.async_call.assert_any_await(
        "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "cool"}, blocking=True
    )
    assert any(
        call.args[:2] == ("climate", "set_temperature") for call in coordinator.hass.services.async_call.await_args_list
    )


@pytest.mark.asyncio
async def test_canonical_manual_off_bypasses_global_automation_switch(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="cool",
        climate_control_enabled=False,
    )
    store.get_settings.return_value = {"climate_control_active": False}
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="cool", attributes={"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16}
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_hvac_mode(HVACMode.OFF)

    coordinator.hass.services.async_call.assert_any_await(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.ac", "hvac_mode": "off"},
        blocking=True,
        context=ANY,
    )


@pytest.mark.asyncio
async def test_canonical_auto_setpoint_is_timed_override_shifting_band(mock_coordinator):
    """A setpoint edit in AUTO keeps automatic control and expires after 3 h."""
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="heat", attributes={"hvac_modes": ["off", "heat", "cool", "heat_cool"]}
    )
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode=None)
    coordinator.data = {
        "rooms": {"living_room": {"heat_target": 21.0, "cool_target": 25.0, "commanded_mode": "heating"}}
    }
    store.async_update_room = AsyncMock()
    coordinator.hass.services.async_call = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")

    with patch("custom_components.roommind.climate.time.time", return_value=1000.0):
        await entity.async_set_temperature(temperature=23.0)

    written = store.async_update_room.await_args[0][1]
    assert written == {
        "room_hvac_mode": None,
        "override_heat": 23.0,
        "override_cool": 27.0,
        "override_until": 1000.0 + 3 * 3600,
        "override_type": "custom",
    }
    coordinator.hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_canonical_auto_setpoint_in_trv_only_room_overrides_heat_only(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(state="heat", attributes={"hvac_modes": ["off", "heat"]})
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.trv", "type": "trv"}], room_hvac_mode=None)
    coordinator.data = {"rooms": {"living_room": {"heat_target": 19.0, "cool_target": 26.0}}}
    store.async_update_room = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.hvac_mode == HVACMode.AUTO
    assert entity.target_temperature == 19.0
    await entity.async_set_temperature(temperature=20.5)

    written = store.async_update_room.await_args[0][1]
    assert written["override_heat"] == 20.5
    assert written["override_cool"] is None
    assert written["room_hvac_mode"] is None


def test_canonical_auto_shows_live_target_of_active_direction(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="off", attributes={"hvac_modes": ["off", "heat", "cool", "heat_cool"]}
    )
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode=None)
    entity = RoomMindClimate(coordinator, "living_room")

    coordinator.data = {
        "rooms": {"living_room": {"heat_target": 20.0, "cool_target": 25.0, "commanded_mode": "cooling"}}
    }
    assert entity.target_temperature == 25.0
    coordinator.data["rooms"]["living_room"]["commanded_mode"] = "heating"
    assert entity.target_temperature == 20.0
    assert (entity.target_temperature_low, entity.target_temperature_high) == (20.0, 25.0)
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE


def test_canonical_persisted_fan_only_reports_off_when_physical_ac_is_off(mock_coordinator):
    coordinator, store = mock_coordinator
    ac = MagicMock(state="off", attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"]})
    coordinator.hass.states.get.return_value = ac
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="fan_only"
    )
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action is None


def test_canonical_persisted_dry_reports_off_when_physical_ac_is_off(mock_coordinator):
    coordinator, store = mock_coordinator
    ac = MagicMock(state="off", attributes={"hvac_modes": ["off", "cool", "dry", "fan_only"]})
    coordinator.hass.states.get.return_value = ac
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="dry")
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action is None


def test_canonical_legacy_heat_cool_is_exposed_as_auto(mock_coordinator):
    coordinator, store = mock_coordinator
    ac = MagicMock(state="off", attributes={"hvac_modes": ["off", "heat", "cool", "fan_only"]})
    coordinator.hass.states.get.return_value = ac
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="heat_cool"
    )
    entity = RoomMindClimate(coordinator, "living_room")

    assert HVACMode.AUTO in entity.hvac_modes
    assert HVACMode.HEAT_COOL not in entity.hvac_modes
    assert entity.hvac_mode == HVACMode.AUTO


@pytest.mark.asyncio
async def test_canonical_manual_cool_temperature_is_forwarded_to_physical_ac(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="cool",
        logical_heat_target=21.0,
        logical_cool_target=26.0,
        climate_control_enabled=False,
    )
    store.get_settings.return_value = {"climate_control_active": False}
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="cool", attributes={"hvac_modes": ["off", "cool", "fan_only"]}
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_temperature(temperature=27.0)

    coordinator.hass.services.async_call.assert_any_await(
        "climate",
        "set_temperature",
        {"entity_id": "climate.ac", "temperature": 27.0},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_canonical_auto_temperature_while_idle_does_not_wake_devices(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="auto",
        logical_heat_target=25.0,
        logical_cool_target=27.0,
    )
    store.async_update_room = AsyncMock()
    coordinator.data = {"rooms": {"living_room": {"commanded_mode": "idle"}}}
    coordinator.hass.states.get.return_value = MagicMock(
        state="off", attributes={"hvac_modes": ["off", "heat", "cool"]}
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_temperature(temperature=27.0)

    coordinator.hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_canonical_manual_cool_temperature_respects_global_round_down(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="cool",
        logical_heat_target=21.0,
        logical_cool_target=26.0,
    )
    store.get_settings.return_value = {"temperature_rounding_mode": "down"}
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="cool",
        attributes={"hvac_modes": ["off", "cool"], "target_temp_step": 1.0},
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_temperature(temperature=26.5)

    coordinator.hass.services.async_call.assert_any_await(
        "climate",
        "set_temperature",
        {"entity_id": "climate.ac", "temperature": 26.0},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_canonical_manual_trv_keeps_supported_half_degree(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.trv", "type": "trv"}],
        room_hvac_mode="heat",
        logical_heat_target=20.0,
        logical_cool_target=25.0,
    )
    store.get_settings.return_value = {"temperature_rounding_mode": "down"}
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="heat",
        attributes={"hvac_modes": ["off", "heat"], "target_temp_step": 0.5},
    )
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_temperature(temperature=20.5)

    coordinator.hass.services.async_call.assert_any_await(
        "climate",
        "set_temperature",
        {"entity_id": "climate.trv", "temperature": 20.5},
        blocking=True,
    )


def test_canonical_off_keeps_temperature_capability_and_last_target(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="off",
        attributes={"hvac_modes": ["off", "heat", "cool"], "fan_modes": ["auto", "low"]},
    )
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        room_last_hvac_mode="cool",
        logical_cool_target=27.0,
    )
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.hvac_mode == HVACMode.OFF
    assert entity.supported_features & ClimateEntityFeature.TARGET_TEMPERATURE
    assert not entity.supported_features & ClimateEntityFeature.FAN_MODE
    assert entity.target_temperature == 27.0


@pytest.mark.asyncio
async def test_canonical_off_temperature_change_never_activates_hardware(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(state="off", attributes={"hvac_modes": ["off", "cool"]})
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        room_last_hvac_mode="cool",
        logical_cool_target=26.0,
    )
    store.async_update_room = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")

    await entity.async_set_temperature(temperature=27.0)

    store.async_update_room.assert_awaited_once_with(
        "living_room", {"logical_heat_target": 21.0, "logical_cool_target": 27.0}
    )
    coordinator.hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_canonical_turn_on_restores_last_mode(mock_coordinator):
    coordinator, store = mock_coordinator
    room = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        room_last_hvac_mode="cool",
    )
    store.get_room.return_value = room
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(state="off", attributes={"hvac_modes": ["off", "cool"]})
    entity = RoomMindClimate(coordinator, "living_room")
    entity._manual_activation_guard = MagicMock()
    entity._async_apply_manual_hvac_mode = AsyncMock()
    entity._async_apply_stored_ac_options = AsyncMock()

    await entity.async_turn_on()

    entity._async_apply_manual_hvac_mode.assert_awaited_once_with("cool", 21.0, 26.0)
    entity._async_apply_stored_ac_options.assert_awaited_once()


@pytest.mark.asyncio
async def test_fan_option_edited_while_off_is_deferred(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        room_last_hvac_mode="cool",
    )
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="off", attributes={"hvac_modes": ["off", "cool"], "fan_modes": ["low", "high"]}
    )
    entity = RoomMindClimate(coordinator, "living_room")

    await entity.async_set_fan_mode("high")

    store.async_update_room.assert_awaited_once_with("living_room", {"room_fan_mode": "high"})
    coordinator.hass.services.async_call.assert_not_called()
    # A plain AC too: the chosen speed holds over the night and profile speeds
    coordinator.hold_adaptive_fan.assert_called_once_with("living_room")


@pytest.mark.asyncio
async def test_manual_fan_option_matching_physical_state_is_not_resent(mock_coordinator):
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="fan_only",
        room_fan_mode="low",
    )
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="fan_only",
        attributes={"hvac_modes": ["off", "fan_only"], "fan_modes": ["low", "high"], "fan_mode": "low"},
    )

    await RoomMindClimate(coordinator, "living_room").async_set_fan_mode("low")

    store.async_update_room.assert_awaited_once_with("living_room", {"room_fan_mode": "low"})
    coordinator.hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_stale_fan_mode_is_not_applied_when_turning_on_fan_only(mock_coordinator):
    """A saved fan mode unsupported by the AC must not block fan-only mode."""
    coordinator, store = mock_coordinator
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}],
        room_hvac_mode="off",
        room_fan_mode="auto",
    )
    store.async_update_room = AsyncMock()
    coordinator.hass.states.get.return_value = MagicMock(
        state="off",
        attributes={"hvac_modes": ["off", "cool", "fan_only"], "fan_modes": ["low", "high"]},
    )
    coordinator.hass.services.async_call = AsyncMock()

    entity = RoomMindClimate(coordinator, "living_room")
    assert entity.fan_mode is None

    await entity.async_set_hvac_mode(HVACMode.FAN_ONLY)

    coordinator.hass.services.async_call.assert_awaited_once_with(
        "climate", "set_hvac_mode", {"entity_id": "climate.ac", "hvac_mode": "fan_only"}, blocking=True
    )


@pytest.mark.asyncio
async def test_canonical_select_auto_returns_room_to_automatic_control(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(state="heat", attributes={"hvac_modes": ["off", "heat"]})
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.trv", "type": "trv"}],
        room_hvac_mode="off",
        override_heat=None,
    )
    store.async_update_room = AsyncMock()
    coordinator.hass.services.async_call = AsyncMock()

    await RoomMindClimate(coordinator, "living_room").async_set_hvac_mode(HVACMode.AUTO)

    written = store.async_update_room.await_args[0][1]
    assert written["room_hvac_mode"] is None
    assert written["override_heat"] is None and written["override_cool"] is None
    assert written["override_type"] is None
    # AUTO never commands hardware directly; RoomMind's loop does.
    coordinator.hass.services.async_call.assert_not_called()


def test_canonical_trv_only_room_in_automatic_control_is_auto_not_off(mock_coordinator):
    """Regression: TRV-only rooms under RoomMind control used to report OFF."""
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(state="heat", attributes={"hvac_modes": ["off", "heat"]})
    store.get_room.return_value = _canonical_room([{"entity_id": "climate.trv", "type": "trv"}], room_hvac_mode=None)
    coordinator.data = {"rooms": {"living_room": {"commanded_mode": "heating", "heat_target": 19.0}}}
    entity = RoomMindClimate(coordinator, "living_room")

    assert entity.hvac_mode == HVACMode.AUTO
    assert entity.hvac_action == HVACAction.HEATING

    coordinator.data["rooms"]["living_room"]["boiler_wait"] = True
    assert entity.hvac_action == HVACAction.IDLE


@pytest.mark.asyncio
async def test_canonical_dry_remembers_and_restores_previous_mode(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="cool", attributes={"hvac_modes": ["off", "heat", "cool", "dry"]}
    )
    room = _canonical_room([{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode=None)
    store.get_room.return_value = room

    async def _update(_area, updates):
        room.update(updates)

    store.async_update_room = AsyncMock(side_effect=_update)
    coordinator.hass.services.async_call = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")
    entity._manual_activation_guard = MagicMock()

    await entity.async_set_hvac_mode(HVACMode.DRY)
    assert room["room_hvac_mode"] == "dry"
    assert room["room_aux_return_mode"] == "auto"

    await entity.async_exit_auxiliary_mode()
    assert room["room_hvac_mode"] is None
    assert room.get("room_last_hvac_mode") == "auto"


@pytest.mark.asyncio
async def test_canonical_turn_on_never_resumes_dry(mock_coordinator):
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="off", attributes={"hvac_modes": ["off", "heat", "cool", "dry"]}
    )
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="off", room_last_hvac_mode="dry"
    )
    entity = RoomMindClimate(coordinator, "living_room")
    entity.async_set_hvac_mode = AsyncMock()

    await entity.async_turn_on()

    entity.async_set_hvac_mode.assert_awaited_once_with(HVACMode.AUTO)


@pytest.mark.asyncio
async def test_exit_auxiliary_to_auto_stops_the_physical_ac(mock_coordinator):
    """Codex P2: with automation disabled nothing else would stop a drying AC."""
    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(
        state="dry", attributes={"hvac_modes": ["off", "heat", "cool", "dry"]}
    )
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.ac", "type": "ac"}], room_hvac_mode="dry", room_aux_return_mode="auto"
    )
    store.async_update_room = AsyncMock()
    entity = RoomMindClimate(coordinator, "living_room")

    with patch("custom_components.roommind.climate.async_turn_off_climate", new=AsyncMock()) as turn_off:
        await entity.async_exit_auxiliary_mode()

    turn_off.assert_awaited_once_with(coordinator.hass, "climate.ac", area_id="living_room")
    assert store.async_update_room.await_args[0][1]["room_hvac_mode"] is None


@pytest.mark.asyncio
async def test_auto_override_is_not_lowered_twice_by_night_setback(mock_coordinator):
    """Codex P2: live targets already include the night delta; store pre-night values."""
    from datetime import datetime

    from homeassistant.util import dt as dt_util

    coordinator, store = mock_coordinator
    coordinator.hass.states.get.return_value = MagicMock(state="heat", attributes={"hvac_modes": ["off", "heat"]})
    store.get_room.return_value = _canonical_room(
        [{"entity_id": "climate.trv", "type": "trv"}],
        room_hvac_mode=None,
        night_mode_enabled=True,
        night_start="22:00",
        night_end="07:00",
        night_ramp_minutes=0,
        night_heat_delta=-0.5,
    )
    # Live target 19.5 = comfort 20 with the -0.5 night setback applied.
    coordinator.data = {"rooms": {"living_room": {"heat_target": 19.5}}}
    store.async_update_room = AsyncMock()
    night = datetime(2026, 11, 3, 2, 0, tzinfo=dt_util.get_default_time_zone())

    with patch("custom_components.roommind.climate.dt_util.now", return_value=night):
        await RoomMindClimate(coordinator, "living_room").async_set_temperature(temperature=21.0)

    # Stored 21.5 so that 21.5 - 0.5 (night) = 21.0 takes effect.
    assert store.async_update_room.await_args[0][1]["override_heat"] == 21.5


@pytest.mark.parametrize("entity_class", [RoomMindOverrideClimate, RoomMindClimate])
@pytest.mark.parametrize(
    "name",
    ["current_temperature", "target_temperature", "target_temperature_low", "target_temperature_high"],
)
def test_temperatures_are_served_under_both_names(entity_class, name):
    """HA 2026.11 reads native_*, older releases the old names; both must be the same property."""
    assert getattr(entity_class, name) is getattr(entity_class, f"native_{name}")


@pytest.mark.parametrize("entity_class", [RoomMindOverrideClimate, RoomMindClimate])
def test_temperature_unit_is_celsius_under_both_names(entity_class, mock_coordinator):
    from homeassistant.const import UnitOfTemperature

    entity = entity_class(mock_coordinator[0], "living_room")
    assert entity._attr_native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.temperature_unit == UnitOfTemperature.CELSIUS


@pytest.mark.asyncio
@pytest.mark.parametrize(("current", "expected"), [("low", ["medium"]), ("medium", [])])
async def test_stored_fan_speed_resent_on_a_mode_change_stays_under_the_ceiling(mock_coordinator, current, expected):
    """P4 F2: the stored room speed re-sent after a mode change respects the device's ceiling."""
    coordinator, store = mock_coordinator
    room = _canonical_room([{"entity_id": "climate.ac", "type": "ac", "max_fan_mode": "medium"}], room_fan_mode="high")
    store.get_room.return_value = room
    coordinator.hass.states.get.return_value = MagicMock(
        state="cool", attributes={"fan_modes": ["low", "medium", "high"], "fan_mode": current}
    )
    coordinator.hass.services.async_call = AsyncMock()
    await RoomMindClimate(coordinator, "living_room")._async_apply_stored_ac_options()
    speeds = [c.args[2]["fan_mode"] for c in coordinator.hass.services.async_call.await_args_list]
    assert speeds == expected
