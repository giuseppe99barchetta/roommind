"""Setting the heat source choice from the panel, an entity or an action."""

from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError

from custom_components.roommind.heat_source_services import SET_SCHEMA
from custom_components.roommind.select import RoomMindHeatSourceSelect
from custom_components.roommind.websocket_api import websocket_set_heat_source

from .test_device_holds import AREA
from .test_device_holds_cycle import Cycle

NOW = "custom_components.roommind.coordinator.time.time"


def _home(hass, entry, **settings):
    home = Cycle(hass, entry, **settings)
    home.store.async_save_settings = AsyncMock(side_effect=home.store.get_settings.return_value.update)
    home.store.get_room.side_effect = lambda area: home.room if area == AREA else None
    home.store.async_update_room = AsyncMock(side_effect=lambda area, changes: home.room.update(changes) or home.room)
    return home


@pytest.mark.asyncio
async def test_the_house_choice_gets_the_default_end(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    with patch(NOW, return_value=1000.0):
        entry = await home.coordinator.async_set_heat_source("radiators")
    assert entry == {"mode": "radiators", "until": 1000.0 + 7200}
    assert home.store.get_settings()["heat_source_choice"] == entry


@pytest.mark.asyncio
async def test_a_room_choice_with_its_own_time(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, heat_source_choice_minutes=60)
    with patch(NOW, return_value=1000.0):
        await home.coordinator.async_set_heat_source("ac", AREA, 0)
        assert home.room["heat_source_choice"] == {"mode": "ac", "until": None}
        await home.coordinator.async_set_heat_source("both", AREA)
    assert home.room["heat_source_choice"] == {"mode": "both", "until": 1000.0 + 3600}


@pytest.mark.asyncio
async def test_wrong_requests_are_refused(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    with pytest.raises(ServiceValidationError):
        await home.coordinator.async_set_heat_source("house")  # the house cannot follow itself
    with pytest.raises(ServiceValidationError):
        await home.coordinator.async_set_heat_source("auto", "nowhere")


def test_the_action_accepts_only_known_modes():
    assert SET_SCHEMA({"mode": "radiators"})["mode"] == "radiators"
    with pytest.raises(vol.Invalid):
        SET_SCHEMA({"mode": "gas"})


@pytest.mark.asyncio
async def test_the_selects_show_and_set_the_choice(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    house = RoomMindHeatSourceSelect(home.coordinator, None)
    room = RoomMindHeatSourceSelect(home.coordinator, AREA)
    assert (house.current_option, room.current_option) == ("auto", "house")
    assert "house" not in house.options and "house" in room.options
    home.coordinator.async_request_refresh = AsyncMock()
    await house.async_select_option("radiators")
    await room.async_select_option("auto")
    assert (house.current_option, room.current_option) == ("radiators", "auto")
    assert house.extra_state_attributes["until"] is not None


@pytest.mark.asyncio
async def test_the_panel_command(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    hass.data["roommind"]["coordinator"] = home.coordinator
    connection = MagicMock()
    handler = inspect.unwrap(websocket_set_heat_source)
    await handler(hass, connection, {"id": 1, "type": "roommind/heat_source/set", "mode": "both", "minutes": 30})
    assert connection.send_result.call_args[0][1]["mode"] == "both"
    await handler(hass, connection, {"id": 2, "type": "roommind/heat_source/set", "mode": "house"})
    connection.send_error.assert_called_once()
