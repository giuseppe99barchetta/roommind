"""The coordinator feeds, saves and restores the heating statistics."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.managers.heating_stats import RoomSample

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import BOILER, Cycle

NOW = "custom_components.roommind.coordinator.time.time"
STORE = "custom_components.roommind.coordinator.Store"


def _store(stored=None, error=None):
    return MagicMock(async_load=AsyncMock(return_value=stored, side_effect=error), async_save=AsyncMock())


async def _sample(home):
    """What one cycle hands to the statistics."""
    with patch.object(home.coordinator._heating_stats, "update") as update:
        await home.cycle()
    return update.call_args


@pytest.mark.asyncio
async def test_a_cycle_records_devices_comfort_and_source(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    await home.cycle()
    call = await _sample(home)
    assert call.kwargs["units"] == {AC: True, BOILER: False}
    assert call.kwargs["not_outdoor"] == {BOILER}
    assert call.kwargs["outdoor"] == 10.0
    assert call.kwargs["rooms"] == {AREA: RoomSample(20.0, 21.0)}
    assert call.kwargs["sources"] == {AREA: "secondary"}
    assert call.kwargs["waits"] == {"power": 0, "min_off": 0, "start_margin": 0, "max_active": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "attrs", "expected"),
    [
        ("heat", {}, True),
        ("off", {}, False),
        ("cool", {}, False),
        ("heat_cool", {"hvac_action": "heating"}, True),
        ("auto", {"hvac_action": "idle"}, False),
        ("unavailable", {}, None),
        ("unknown", {}, None),
    ],
)
async def test_only_heating_counts_and_unavailable_is_unknown(hass, mock_config_entry, state, attrs, expected):
    home = Cycle(hass, mock_config_entry)
    home.states[AC] = SimpleNamespace(state=state, attributes=attrs)
    assert home.coordinator._is_set_to_heat(AC) is expected
    assert home.coordinator._is_set_to_heat("climate.missing") is None


@pytest.mark.asyncio
async def test_a_room_waiting_for_the_margin_is_counted(hass, mock_config_entry):
    group = {"id": "g", "name": "Outdoor", "members": [AC], "start_margin": 0.5}
    home = Cycle(hass, mock_config_entry, compressor_groups=[group])
    home.weather(room=20.7, outdoor=10.0)
    call = await _sample(home)
    assert call.kwargs["waits"]["start_margin"] == 1
    assert call.kwargs["sources"] == {AREA: None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [{"window_open": True}, {"window_pending": True}, {"force_off": True}, {"current_temp": None}]
)
async def test_comfort_ignores_rooms_that_should_not_be_warm(hass, mock_config_entry, change):
    home = Cycle(hass, mock_config_entry)
    state = {"current_temp": 20.0, "heat_target": 21.0}
    room = {"climate_control_enabled": True}
    sample = home.coordinator._comfort_sample
    assert sample(room, state) == RoomSample(20.0, 21.0)
    assert sample(room, {**state, **change}) is None
    assert sample({"climate_control_enabled": False}, state) is None
    assert sample({"is_outdoor": True}, state) is None
    assert sample({"climate_mode": "cool_only"}, state) is None


@pytest.mark.asyncio
async def test_the_settings_that_matter_are_watched(hass, mock_config_entry):
    group = {"id": "g", "name": "Outdoor", "members": [AC], "min_off_minutes": 20}
    home = Cycle(hass, mock_config_entry, compressor_groups=[group], heat_source_min_switch_minutes=30)
    settings = (await _sample(home)).kwargs["settings"]
    assert settings["group:g|min_off_minutes"] == 20
    assert settings["group:g|min_run_minutes"] == 15  # its default
    assert settings["group:g|start_margin"] == 0.2
    assert settings["heat_source_min_switch_minutes"] == 30
    assert settings["outdoor_temp_sensor"] == "sensor.outdoor_temp"
    assert settings[f"room:{AREA}|comfort_heat"] == 21.0
    assert "version" in settings


@pytest.mark.asyncio
async def test_a_failure_in_the_statistics_never_stops_the_control(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    with patch.object(home.coordinator._heating_stats, "update", side_effect=RuntimeError("boom")):
        await home.cycle()
    assert home.started(AC)


@pytest.mark.asyncio
async def test_stored_statistics_continue_and_are_saved_every_15_minutes(hass, mock_config_entry):
    store = _store({"changes": [[1_799_999_000.0, "x", 1, 2]]})
    with patch(STORE, return_value=store):
        home = Cycle(hass, mock_config_entry)
        with patch(NOW, return_value=1_800_000_000.0):
            await home.cycle()
            await home.cycle()
        assert home.coordinator._heating_stats.data["changes"][0] == [1_799_999_000.0, "x", 1, 2]
        store.async_load.assert_awaited_once()
        store.async_save.assert_not_awaited()
        with patch(NOW, return_value=1_800_000_000.0 + 901):
            await home.cycle()
            await home.cycle()
    store.async_save.assert_awaited_once()
    assert store.async_save.await_args.args[0]["changes"][0] == [1_799_999_000.0, "x", 1, 2]


@pytest.mark.asyncio
async def test_statistics_that_could_not_be_read_are_never_overwritten(hass, mock_config_entry):
    store = _store(error=OSError("disk"))
    with patch(STORE, return_value=store):
        home = Cycle(hass, mock_config_entry)
        await home.cycle()
        await home.coordinator.async_save_statistics()
    store.async_save.assert_not_awaited()


@pytest.mark.asyncio
async def test_nothing_is_saved_before_the_stored_data_was_read(hass, mock_config_entry):
    store = _store({})
    with patch(STORE, return_value=store):
        home = Cycle(hass, mock_config_entry)
        await home.coordinator.async_save_statistics()
        store.async_save.assert_not_awaited()
        await home.cycle()
        await home.coordinator.async_save_statistics()
    store.async_save.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_save_does_not_stop_the_cycle(hass, mock_config_entry):
    store = _store({})
    store.async_save.side_effect = OSError("full")
    with patch(STORE, return_value=store):
        home = Cycle(hass, mock_config_entry)
        await home.cycle()
        await home.coordinator.async_save_statistics()
