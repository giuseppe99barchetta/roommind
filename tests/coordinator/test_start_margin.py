"""The first AC of a compressor group waits for a larger gap, the others may join it."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from custom_components.roommind.managers.compressor_group_manager import CompressorGroupManager

from .test_device_holds import AC, AREA, OTHER
from .test_device_holds_cycle import TRV, Cycle

TARGET = 21.0
BUDGET = {
    "power_budget_enabled": True,
    "power_sensor": "sensor.house",
    "power_sensor_mode": "available",
}


def _group(**extra):
    return {"id": "g", "name": "Outdoor", "members": [AC, OTHER], "min_run_minutes": 15, "min_off_minutes": 5, **extra}


def _home(hass, entry, margin=0.5, **kwargs):
    group = _group() if margin is None else _group(start_margin=margin)
    home = Cycle(hass, entry, **{"compressor_groups": [group], **kwargs})
    home.states[OTHER].state = "off"
    return home


async def _at(home, gap):
    home.weather(room=round(TARGET - gap, 2), outdoor=10.0)
    return await home.cycle()


@pytest.mark.asyncio
@pytest.mark.parametrize("margin", [None, 0.2])
async def test_without_a_larger_margin_nothing_changes(hass, mock_config_entry, margin):
    home = _home(hass, mock_config_entry, margin)
    await _at(home, 0.3)
    assert home.started(AC)


@pytest.mark.asyncio
async def test_the_first_ac_waits_until_the_margin_is_reached(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    for gap in (0.3, 0.4):
        state = await _at(home, gap)
        assert not home.started(AC)
        assert not home.started(TRV)
        assert state["mode"] == state["commanded_mode"] == "idle"
        assert state["compressor_protection_reason"] == "start_margin"
        assert not home.boiler_demand
    state = await _at(home, 0.5)
    assert home.started(AC)
    assert state["compressor_protection_reason"] is None


@pytest.mark.asyncio
async def test_a_room_may_join_a_group_that_already_runs(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.states[OTHER].state = "heat"
    await _at(home, 0.3)
    assert home.started(AC)


@pytest.mark.asyncio
async def test_a_started_group_counts_before_its_device_reports_it(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.coordinator._compressor_manager.load_groups([_group(start_margin=0.5)])
    home.coordinator._compressor_manager.update_member(OTHER, True)
    await _at(home, 0.3)
    assert home.started(AC)


@pytest.mark.asyncio
async def test_a_running_ac_is_not_stopped_by_the_margin(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await _at(home, 0.6)
    assert home.states[AC].state == "heat"
    state = await _at(home, 0.1)
    assert home.states[AC].state == "heat"
    assert state["compressor_protection_reason"] != "start_margin"


@pytest.mark.asyncio
async def test_an_ac_outside_the_group_is_not_delayed(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, compressor_groups=[{**_group(start_margin=0.5), "members": [OTHER]}])
    await _at(home, 0.3)
    assert home.started(AC)


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [False, True])
async def test_a_persons_request_is_not_delayed_for_half_an_hour(hass, mock_config_entry, budget):
    home = _home(hass, mock_config_entry, **({"power_budget_enabled": budget}))
    clock = "custom_components.roommind.coordinator.time.monotonic"
    home.coordinator._compressor_manager.load_groups([_group(start_margin=0.5)])
    home.store.get_room.return_value = home.room
    with patch(clock, return_value=100_000.0):
        home.coordinator.prioritize_manual_request(AREA)
    with patch(clock, return_value=100_000.0 + 31 * 60):
        assert home.coordinator._acs_below_start_margin(AREA, home.room, 0.3) == {AC}
    with patch(clock, return_value=100_000.0 + 29 * 60):
        assert home.coordinator._acs_below_start_margin(AREA, home.room, 0.3) == set()
        changed = {**home.room, "override_heat": 18.0}
        assert home.coordinator._acs_below_start_margin(AREA, changed, 0.3) == {AC}


@pytest.mark.asyncio
async def test_waiting_for_the_margin_reserves_no_power(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, orchestrated=False, trv=False, boiler=False, **BUDGET)
    home.room["heat_pump_power_watts"] = 800
    with patch.object(
        home.coordinator._power_budget_manager,
        "request_heat_pump",
        wraps=home.coordinator._power_budget_manager.request_heat_pump,
    ) as request:
        await _at(home, 0.3)
    request.assert_not_called()


@pytest.mark.asyncio
async def test_radiators_waiting_for_the_boiler_keep_their_demand(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, boiler_min_demand_rooms=20, boiler_max_wait_minutes=0)
    home.weather(room=TARGET - 0.3, outdoor=1.0)
    state = await home.cycle()
    assert home.boiler_demand == {AREA}
    assert state["boiler_wait"] is True
    assert not home.started(AC)  # its stand-in waits for the margin too


@pytest.mark.asyncio
async def test_in_a_room_without_source_selection_only_the_ac_waits(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, orchestrated=False, boiler=False)
    state = await _at(home, 0.3)
    assert home.started(TRV)
    assert not home.started(AC)
    assert state["mode"] == "heating"


def test_the_margin_never_goes_below_the_normal_start_difference():
    manager = CompressorGroupManager()
    manager.load_groups([_group(start_margin=0.1)])
    assert manager.start_margin(AC) is None
    manager.load_groups([_group(start_margin=0.7)])
    assert manager.start_margin(AC) == 0.7
    assert manager.start_margin("climate.other") is None


def test_a_deleted_room_leaves_no_request_or_source_behind(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.coordinator._manual_starts[AREA] = ((), 0.0)
    home.coordinator._last_heat_source[AREA] = ("primary", 0.0)
    with patch("homeassistant.helpers.entity_registry.async_get"):
        home.coordinator._forget_room(AREA)
    assert AREA not in home.coordinator._manual_starts
    assert AREA not in home.coordinator._last_heat_source
