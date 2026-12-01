"""Cold rooms are reported whether or not anything heats them."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from .test_device_holds import AREA
from .test_device_holds_cycle import TEMP, Cycle

SEND = "custom_components.roommind.coordinator.async_send_mold_notification"
DISMISS = "custom_components.roommind.coordinator.dismiss_mold_notification"
CLOCK = "custom_components.roommind.managers.cold_room_manager.monotonic"
TARGETS = [{"entity_id": "notify.phone", "person_entity": "", "notify_when": "always"}]


async def _alerts(home, *minutes):
    """Tags of the alerts sent during cycles at these minutes."""
    sent = []
    with patch(SEND, AsyncMock()) as send:
        for minute in minutes:
            with patch(CLOCK, return_value=minute * 60.0):
                await home.cycle()
        sent = [(call.kwargs["tag_suffix"], call.args[2]) for call in send.call_args_list]
    return sent


def _home(hass, entry, *, room=None, temp=14.0, **kwargs):
    home = Cycle(hass, entry, **{"mold_notification_targets": TARGETS, **kwargs})
    home.room.update(room or {})
    home.weather(room=temp, outdoor=-5.0)
    return home


@pytest.mark.asyncio
async def test_a_cold_room_is_reported_after_half_an_hour(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    assert await _alerts(home, 0, 29) == []
    assert await _alerts(home, 30, 31) == [("cold", TARGETS)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("room", "settings"),
    [
        ({}, {"climate_control_active": False}),
        ({"climate_control_enabled": False}, {}),
        ({}, {"boiler_min_demand_rooms": 20, "boiler_max_wait_minutes": 0}),
        ({"anomaly_detection_enabled": False}, {}),
    ],
)
async def test_it_does_not_depend_on_the_heating(hass, mock_config_entry, room, settings):
    home = _home(hass, mock_config_entry, room=room, **settings)
    assert await _alerts(home, 0, 30) == [("cold", TARGETS)]


@pytest.mark.asyncio
async def test_a_room_that_cannot_be_processed_is_still_watched(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.coordinator._async_process_room = AsyncMock(side_effect=RuntimeError)
    with patch(SEND, AsyncMock()) as send:
        for minute in (0, 30):
            with patch(CLOCK, return_value=minute * 60.0):
                await home.coordinator._async_update_data()
    assert [call.kwargs["tag_suffix"] for call in send.call_args_list] == ["cold"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("room", "settings"),
    [
        ({"cold_alert_temperature": 0}, {}),
        ({"cold_alert_temperature": 13}, {}),
        ({"is_outdoor": True}, {}),
        ({}, {"mold_notifications_enabled": False}),
    ],
)
async def test_it_can_be_changed_or_switched_off(hass, mock_config_entry, room, settings):
    home = _home(hass, mock_config_entry, room=room, **settings)
    assert await _alerts(home, 0, 60) == []


@pytest.mark.asyncio
async def test_the_delay_can_be_changed(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room={"cold_alert_minutes": 10})
    assert await _alerts(home, 0, 10) == [("cold", TARGETS)]


@pytest.mark.asyncio
async def test_a_silent_sensor_is_reported(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, temp=19.0)
    home.states[TEMP] = SimpleNamespace(state="unavailable", attributes={})
    assert await _alerts(home, 0, 30) == [("no_reading", TARGETS)]


@pytest.mark.asyncio
async def test_a_warm_room_takes_the_message_back(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _alerts(home, 0, 30)
    home.weather(room=18.0, outdoor=5.0)
    with patch(DISMISS) as dismiss, patch(CLOCK, return_value=31 * 60.0):
        await home.cycle()
    assert (AREA, "cold") in [call.args[1:] for call in dismiss.call_args_list]


@pytest.mark.asyncio
async def test_a_failed_message_does_not_stop_the_cycle(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    with patch(SEND, AsyncMock(side_effect=RuntimeError)):
        for minute in (0, 30):
            with patch(CLOCK, return_value=minute * 60.0):
                assert (await home.cycle())["current_temp"] == 14.0
