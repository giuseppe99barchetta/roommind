"""Optional: the last AC of a group runs on gently instead of stopping at the target."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from .test_device_holds import AC, AREA, OTHER
from .test_device_holds_cycle import Cycle

CLOCK = "custom_components.roommind.managers.compressor_group_manager.monotonic"
TARGET = 21.0


class Modulation(Cycle):
    """An AC that has heated for longer than the group's minimum run."""

    def __init__(self, hass, entry, *, minutes=30, group=None, **kwargs):
        self.group = {
            "id": "g",
            "name": "Outdoor",
            "members": [AC, OTHER],
            "min_run_minutes": 15,
            "min_off_minutes": 5,
            **({} if minutes is None else {"modulate_minutes": minutes}),
            **(group or {}),
        }
        super().__init__(hass, entry, compressor_groups=[self.group], **kwargs)

    async def at(self, minute, room, outdoor=10.0):
        self.weather(room=room, outdoor=outdoor)
        # Bang-bang has its own minimum run: it must not be what keeps the AC on
        if AREA in self.coordinator._mode_on_since:
            self.coordinator._mode_on_since[AREA] -= 3600
        with patch(CLOCK, return_value=minute * 60.0):
            return await self.cycle()

    async def warm_up(self):
        await self.at(0, 20.0)
        assert self.states[AC].state == "heat"
        await self.at(20, 20.9)

    @property
    def on(self):
        return self.states[AC].state == "heat"


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [None, 0])
async def test_off_by_default(hass, mock_config_entry, minutes):
    home = Modulation(hass, mock_config_entry, minutes=minutes)
    await home.warm_up()
    await home.at(21, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_the_ac_runs_on_for_the_set_time_and_then_stops(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    for minute in (21, 35, 50):
        state = await home.at(minute, TARGET + 0.1)
        assert home.on
        assert state["mode"] == "idle"
        assert state["compressor_protection_reason"] == "modulating"
        assert not home.boiler_demand
    state = await home.at(51, TARGET + 0.1)
    assert not home.on
    assert state["compressor_protection_reason"] is None


@pytest.mark.asyncio
async def test_it_stops_when_the_room_gets_too_warm(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    await home.at(21, TARGET + 0.4)
    assert home.on
    await home.at(22, TARGET + 0.5)
    assert not home.on


@pytest.mark.asyncio
async def test_the_minimum_run_comes_first(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.at(0, 20.0)
    state = await home.at(5, TARGET + 0.1)
    assert state["compressor_protection_reason"] == "min_run"
    state = await home.at(16, TARGET + 0.1)
    assert state["compressor_protection_reason"] == "modulating"
    await home.at(45, TARGET + 0.1)
    assert home.on
    await home.at(46, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_new_heating_gives_a_new_time(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    await home.at(21, TARGET + 0.1)
    await home.at(45, 20.5)
    await home.at(50, TARGET + 0.1)
    await home.at(79, TARGET + 0.1)
    assert home.on
    await home.at(80, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_an_ac_stops_while_another_one_keeps_the_compressor_on(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    home.states[OTHER].state = "heat"  # The other head runs too
    home.coordinator._compressor_manager.update_member(OTHER, True)
    await home.at(21, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_it_gives_way_to_a_room_that_waits_for_power(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    await home.at(21, TARGET + 0.1)
    assert home.on
    home.coordinator.rooms = {**home.coordinator.rooms, "study": {"power_budget_reason": "insufficient_power"}}
    await home.at(22, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_it_never_turns_an_ac_back_on(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    await home.at(21, TARGET + 0.1)
    home.states[AC].state = "off"  # by hand
    await home.at(22, TARGET + 0.1)
    assert not home.on
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_a_lower_target_ends_it(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    await home.warm_up()
    home.room.update(comfort_heat=19.0, eco_heat=17.0)
    await home.at(21, TARGET + 0.1)
    assert not home.on


@pytest.mark.asyncio
async def test_the_outdoor_limit_of_the_ac_ends_it(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry)
    home.room["heat_source_ac_min_outdoor"] = 0.0
    await home.warm_up()
    await home.at(21, TARGET + 0.1, outdoor=-1.0)
    assert not home.on


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [{"master_entity": "climate.master"}, {"action_script": "script.outdoor"}])
async def test_not_with_a_master_or_a_script(hass, mock_config_entry, group):
    home = Modulation(hass, mock_config_entry, group=group)
    await home.warm_up()
    await home.at(21, TARGET + 0.1)
    assert home.coordinator._compressor_manager.modulation_seconds(AC) == 0
    assert not home.on


@pytest.mark.asyncio
async def test_one_mode_for_all_runs_on_and_keeps_the_group_in_heat(hass, mock_config_entry):
    """A multi-split: the head runs on in heat and the group's one mode stays heat under it."""
    home = Modulation(hass, mock_config_entry, group={"enforce_uniform_mode": True})
    await home.warm_up()
    manager = home.coordinator._compressor_manager
    for minute in (21, 35):
        state = await home.at(minute, TARGET + 0.1)
        assert home.on
        assert state["compressor_protection_reason"] == "modulating"
        assert manager.get_enforced_action(AC) == "heat"


@pytest.mark.asyncio
async def test_one_mode_for_all_never_runs_on_while_the_group_cools(hass, mock_config_entry):
    home = Modulation(hass, mock_config_entry, group={"enforce_uniform_mode": True})
    await home.warm_up()
    manager = home.coordinator._compressor_manager
    manager.set_demand_action("g", "cool")
    assert manager.modulation_seconds(AC) == 0
    manager.set_demand_action("g", "heat")
    assert manager.modulation_seconds(AC) == 30 * 60
