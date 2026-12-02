"""Above the supply limit for about a minute, the newest AC is switched off before the meter trips."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from .test_device_holds import AC, OTHER
from .test_device_holds_cycle import Cycle

CLOCK = "custom_components.roommind.managers.power_budget_manager.monotonic"
SEND = "custom_components.roommind.coordinator.async_send_mold_notification"
BUDGET = {
    "power_budget_enabled": True,
    "power_sensor": "sensor.house",
    "power_sensor_mode": "consumption",
    "power_budget_max_watts": 3300,
}


def _home(hass, entry, **settings):
    home = Cycle(hass, entry, acs=(AC, OTHER), **{**BUDGET, **settings})
    home.room["heat_pump_power_watts"] = 800
    home.weather(room=20.9, outdoor=10.0)
    return home


def _running(home):
    """Both ACs heat (the living room one started first), unless RoomMind switched one off for good."""
    held = set(_held(home))
    for eid, since in ((AC, 100.0), (OTHER, 200.0)):
        if eid not in held:
            home.states[eid] = home.ac("heat")
            home.states[eid].last_changed = SimpleNamespace(timestamp=lambda since=since: since)


async def _meter(home, second, watts):
    _running(home)
    home.states["sensor.house"] = SimpleNamespace(state=str(watts), attributes={"unit_of_measurement": "W"})
    with patch(CLOCK, return_value=float(second)), patch(SEND, AsyncMock()) as send:
        await home.cycle()
    return send


def _held(home):
    return sorted(hold.entity_id for hold in home.coordinator._device_holds._holds.values())


@pytest.mark.asyncio
async def test_a_minute_over_the_limit_stops_the_newest_ac(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _meter(home, 0, 3940)
    assert _held(home) == []
    send = await _meter(home, 61, 4215)
    assert _held(home) == [OTHER]  # started last
    assert home.states[OTHER].state == "off"
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_one_more_minute_before_the_next(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _meter(home, 0, 3940)
    await _meter(home, 61, 4215)
    await _meter(home, 90, 4100)
    assert _held(home) == [OTHER]
    await _meter(home, 125, 4050)
    assert _held(home) == sorted([AC, OTHER])


@pytest.mark.asyncio
async def test_a_short_peak_stops_nothing(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _meter(home, 0, 3940)
    await _meter(home, 61, 2500)
    await _meter(home, 125, 3500)
    assert _held(home) == []


@pytest.mark.asyncio
async def test_it_can_be_switched_off(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, power_overload_shedding=False)
    await _meter(home, 0, 3940)
    await _meter(home, 61, 4215)
    assert _held(home) == []


@pytest.mark.asyncio
async def test_a_stale_reading_stops_nothing(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _meter(home, 0, 3940)
    with patch(CLOCK, return_value=61.0):
        await home.cycle()  # the same value: no new reading
    assert _held(home) == []


@pytest.mark.asyncio
async def test_a_start_alone_is_measured_on_the_meter(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, **{**BUDGET, "power_budget_max_watts": 3300})
    home.room["heat_pump_power_watts"] = 800
    home.states["sensor.house"] = SimpleNamespace(state="800", attributes={"unit_of_measurement": "W"})
    home.weather(room=18.0, outdoor=10.0)
    await home.cycle()
    assert home.started(AC)
    since, baseline, peak, spoiled = home.coordinator._start_power._open["living_room_abc12345"]
    assert (baseline, spoiled) == (800.0, False)


@pytest.mark.asyncio
async def test_a_start_while_another_ac_runs_is_not_measured(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, acs=(AC, OTHER), **{**BUDGET, "power_budget_max_watts": 3300})
    home.room["heat_pump_power_watts"] = 800
    home.states["sensor.house"] = SimpleNamespace(state="800", attributes={"unit_of_measurement": "W"})
    home.states[OTHER] = home.ac("heat")  # already running
    home.weather(room=18.0, outdoor=10.0)
    await home.cycle()
    assert home.started(AC)
    assert home.coordinator._start_power._open == {}


@pytest.mark.asyncio
async def test_the_room_shows_the_meter_as_the_source_of_its_reservation(hass, mock_config_entry):
    saved = {"living_room_abc12345": [1900.0, 2100.0, 2000.0]}
    home = Cycle(hass, mock_config_entry, **BUDGET, ac_start_power=saved)  # restored on the first cycle
    home.room["heat_pump_power_watts"] = 800
    home.room["devices"][0]["power_sensor_entity_id"] = "sensor.ac_power"
    home.states["sensor.ac_power"] = SimpleNamespace(state="0", attributes={"unit_of_measurement": "W"})
    home.states["sensor.house"] = SimpleNamespace(state="800", attributes={"unit_of_measurement": "W"})
    state = await home.cycle()
    heating = state["power_budget_estimates"]["heating"]
    assert heating == {"watts": 2310.0, "source": "meter", "samples": 3}
