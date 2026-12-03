"""Optional: a room whose AC waits for power long enough heats with its radiators meanwhile."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
    # Started with the radiators still open: they close once the AC is seen running
    assert state["active_heat_sources"] == "both"
    assert home.boiler_demand == {AREA}
    state = await _at(home, 32)
    assert state["active_heat_sources"] == "secondary"
    assert not home.boiler_demand
    assert AREA not in home.coordinator._power_wait_fallback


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


GROUP = [{"id": "g", "name": "Outdoor", "members": [AC], "min_off_minutes": 5}]


async def _covered(home):
    """The AC waited 30 minutes: the radiators heat, then power comes back."""
    await _at(home, 0)
    state = await _at(home, 30)
    assert state["heat_source_reason"] == "power_wait"
    home.power(3000)


def _group(home):
    return home.coordinator._compressor_manager.get_state("g")


@pytest.mark.asyncio
async def test_power_back_but_the_group_still_resting_keeps_the_radiators(hass, mock_config_entry):
    """3 Dec 08:40: the budget had power again, the AC could not start (group minimum off), the
    radiators closed anyway and the boiler stopped after 2 minutes."""
    home = _home(hass, mock_config_entry, compressor_groups=GROUP)
    await _covered(home)
    for minute in (31, 32, 33):
        _group(home).compressor_off_since = time.monotonic()  # Another head just stopped
        with patch("custom_components.roommind.repairs.async_sync_room_issues", AsyncMock()):
            state = await _at(home, minute)
        assert not home.started(AC)
        assert state["active_heat_sources"] == "primary"
        assert home.boiler_demand == {AREA}
    _group(home).compressor_off_since = None
    with patch("custom_components.roommind.repairs.async_sync_room_issues", AsyncMock()):
        state = await _at(home, 34)
    assert home.started(AC)
    assert state["active_heat_sources"] == "both"


@pytest.mark.asyncio
async def test_a_young_boiler_run_keeps_the_radiators_until_its_minimum_run(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, boiler_min_run_minutes=10)
    await _covered(home)
    await _at(home, 31)
    assert home.started(AC)
    boiler = home.coordinator._boiler_manager
    with patch.object(boiler, "radiators_must_stay", return_value=True):
        state = await _at(home, 32)  # The AC runs, but the boiler run is younger than 10 minutes
    assert state["active_heat_sources"] == "both"
    assert home.boiler_demand == {AREA}
    with patch.object(boiler, "radiators_must_stay", return_value=False):
        state = await _at(home, 33)  # Run long enough
    assert state["active_heat_sources"] == "secondary"


def test_the_boiler_guard_counts_from_the_real_start():
    from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState

    boiler = BoilerManager(None)
    boiler.state, boiler._on_since = BoilerState.ON, time.monotonic() - 120
    assert boiler.radiators_must_stay("a", 600)
    boiler._on_since = time.monotonic() - 601
    assert not boiler.radiators_must_stay("a", 600)
    boiler.state, boiler.demand_rooms = BoilerState.PREOPENING, {"a"}
    assert boiler.radiators_must_stay("a", 600)  # Starting for this room
    assert not boiler.radiators_must_stay("b", 600)
    boiler.state = BoilerState.OFF
    assert not boiler.radiators_must_stay("a", 600)


@pytest.mark.asyncio
async def test_the_switch_time_comes_first(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, heat_source_min_switch_minutes=20)
    await _covered(home)
    state = await _at(home, 31)
    assert not home.started(AC)
    assert state["active_heat_sources"] == "primary"
    home.coordinator._power_wait_fallback[AREA]["since"] -= 20 * 60
    home.coordinator._last_heat_source[AREA] = ("primary", time.monotonic() - 20 * 60)
    await _at(home, 51)
    assert home.started(AC)


@pytest.mark.asyncio
async def test_a_group_heating_the_other_way_keeps_the_radiators(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, compressor_groups=[{**GROUP[0], "enforce_uniform_mode": True}])
    await _covered(home)
    with patch.object(home.coordinator._compressor_manager, "get_enforced_action", return_value="cool"):
        state = await _at(home, 31)
    assert not home.started(AC)
    assert state["active_heat_sources"] == "primary"


@pytest.mark.asyncio
async def test_cold_weather_routing_to_the_radiators_means_no_handback(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _covered(home)
    home.weather(room=19.5, outdoor=-10.0)  # Below the AC threshold: radiators only
    state = await _at(home, 31)
    assert not home.started(AC)
    assert state["active_heat_sources"] == "primary"


@pytest.mark.asyncio
async def test_a_new_choice_ends_the_hold(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _covered(home)
    home.room["heat_source_choice"] = {"mode": "radiators", "until": None}
    state = await _at(home, 31)
    assert AREA not in home.coordinator._power_wait_fallback
    assert state["active_heat_sources"] == "primary"
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_the_wait_start_is_kept_until_the_handback(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    first = await _at(home, 0)
    since = first["power_budget_waiting_since"]
    assert since is not None
    home.coordinator.rooms[AREA] = first
    state = await _at(home, 30)
    assert state["power_budget_waiting_since"] == since
    home.coordinator.rooms[AREA] = state
    home.power(3000)
    state = await _at(home, 31)  # No refusal now, but the AC is not running yet
    assert state["power_budget_waiting_since"] == since
    home.coordinator.rooms[AREA] = state
    state = await _at(home, 32)
    assert state["power_budget_waiting_since"] is None


@pytest.mark.asyncio
async def test_without_a_boiler_the_ac_takes_back_once_it_runs(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, boiler=False, **BUDGET, power_wait_radiator_minutes=30)
    home.room["heat_pump_power_watts"] = 800
    home.weather(room=19.5, outdoor=10.0)
    home.power(0)
    await _covered(home)
    state = await _at(home, 31)
    assert home.started(AC)
    assert state["active_heat_sources"] == "both"
    state = await _at(home, 32)
    assert state["active_heat_sources"] == "secondary"


@pytest.mark.asyncio
async def test_a_remote_cooling_start_does_not_end_the_wait(hass, mock_config_entry):
    """Someone set the AC to COOL from its app: that is no heating handback."""
    home = _home(hass, mock_config_entry, heat_source_min_switch_minutes=20)
    await _covered(home)
    home.states[AC] = SimpleNamespace(state="cool", attributes={**home.states[AC].attributes})
    state = await _at(home, 31)
    assert AREA in home.coordinator._power_wait_fallback
    assert home.boiler_demand == {AREA}
    assert state["active_heat_sources"] == "primary"
