"""Optional: a room whose AC waits for power long enough heats with its radiators meanwhile."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import TRV, Cycle

NOW = "custom_components.roommind.coordinator.time.time"
T0 = 1_800_000_000.0
BUDGET = {"power_budget_enabled": True, "power_sensor": "sensor.house", "power_sensor_mode": "available"}


def _home(hass, entry, minutes=30, **settings):
    extra = {} if minutes is None else {"power_wait_radiator_minutes": minutes}
    home = Cycle(hass, entry, **{**BUDGET, **extra, **settings})
    home.room["heat_pump_power_watts"] = 800
    home.weather(room=19.5, outdoor=10.0)  # the AC is the preferred source
    home.power(0)
    return home


def _power(self, watts):
    self.states["sensor.house"] = SimpleNamespace(state=str(watts), attributes={"unit_of_measurement": "W"})


Cycle.power = _power


async def _at(home, minute):
    with patch(NOW, return_value=T0 + minute * 60):
        return await home.cycle()


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [None, 0])
async def test_off_by_default_the_room_waits(hass, mock_config_entry, minutes):
    home = _home(hass, mock_config_entry, minutes)
    for minute in (0, 60):
        state = await _at(home, minute)
    assert state["power_budget_reason"] == "insufficient_power"
    assert not home.boiler_demand
    assert state["active_heat_sources"] == "secondary"


@pytest.mark.asyncio
async def test_after_the_wait_the_radiators_take_over(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _at(home, 0)
    state = await _at(home, 29)
    assert not home.boiler_demand
    state = await _at(home, 30)
    assert home.boiler_demand == {AREA}
    assert state["active_heat_sources"] == "primary"
    assert state["heat_source_reason"] == "power_wait"
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_with_power_again_the_ac_takes_back(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _at(home, 0)
    await _at(home, 30)
    home.power(3000)
    state = await _at(home, 31)
    assert home.started(AC)
    assert state["active_heat_sources"] == "secondary"
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_a_short_wait_starts_again_from_zero(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _at(home, 0)
    home.weather(room=22.0, outdoor=10.0)  # warm enough: nothing waits
    await _at(home, 20)
    home.weather(room=19.5, outdoor=10.0)
    await _at(home, 25)
    await _at(home, 50)
    assert not home.boiler_demand
    await _at(home, 55)
    assert home.boiler_demand == {AREA}


@pytest.mark.asyncio
async def test_a_room_that_needs_no_heat_does_not_ask(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _at(home, 0)
    home.weather(room=22.0, outdoor=10.0)
    await _at(home, 40)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_the_boiler_safety_still_decides(hass, mock_config_entry):
    """Asking is not starting: with the boiler blocked the radiators stay closed."""
    home = _home(hass, mock_config_entry, boiler_min_demand_rooms=20, boiler_max_wait_minutes=0)
    await _at(home, 0)
    state = await _at(home, 30)
    assert home.boiler_demand == {AREA}
    assert not home.coordinator._boiler_manager.heat_available
    assert not home.started(TRV)
    assert state["boiler_wait"] is True
