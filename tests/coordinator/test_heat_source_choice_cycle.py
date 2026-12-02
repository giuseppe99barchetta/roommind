"""A person's heat source choice routes the room, and the boiler keeps all its rules."""

from __future__ import annotations

import time

import pytest

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import TRV, Cycle


def _home(hass, entry, house=None, room=None, **settings):
    if house is not None:
        settings["heat_source_choice"] = {"mode": house, "until": None}
    home = Cycle(hass, entry, **settings)
    if room is not None:
        home.room["heat_source_choice"] = {"mode": room, "until": None}
    home.weather(room=19.5, outdoor=10.0)  # mild: the AC would be chosen
    return home


@pytest.mark.asyncio
async def test_automatic_keeps_the_usual_choice(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "auto")
    state = await home.cycle()
    assert state["active_heat_sources"] == "secondary"
    assert home.started(AC)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_radiators_for_the_house_ask_the_boiler(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "radiators")
    state = await home.cycle()
    assert state["active_heat_sources"] == "primary"
    assert state["heat_source_reason"] == "manual_choice"
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_radiators_do_not_fall_back_to_the_ac_while_the_boiler_waits(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "radiators", boiler_min_demand_rooms=20, boiler_max_wait_minutes=0)
    state = await home.cycle()
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)
    assert state["boiler_wait"] is True


@pytest.mark.asyncio
async def test_both_heat_together(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "both")
    state = await home.cycle()
    assert state["active_heat_sources"] == "both"
    assert home.boiler_demand == {AREA}
    assert home.started(AC)


@pytest.mark.asyncio
async def test_acs_only_never_ask_the_boiler(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac")
    home.weather(room=19.5, outdoor=-5.0)  # cold: the radiators would be chosen
    state = await home.cycle()
    assert state["active_heat_sources"] == "secondary"
    assert not home.boiler_demand
    assert home.started(AC)


@pytest.mark.asyncio
async def test_a_room_with_radiators_only_stays_off_with_acs_only(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, acs=(), orchestrated=False, heat_source_choice={"mode": "ac", "until": None})
    home.weather(room=19.0, outdoor=5.0)
    state = await home.cycle()
    assert state["mode"] == "idle"
    assert not home.boiler_demand
    assert not home.started(TRV)


@pytest.mark.asyncio
async def test_a_room_with_an_ac_only_keeps_it_with_radiators_chosen(hass, mock_config_entry):
    home = Cycle(
        hass, mock_config_entry, trv=False, orchestrated=False, heat_source_choice={"mode": "radiators", "until": None}
    )
    home.weather(room=19.0, outdoor=10.0)
    await home.cycle()
    assert home.started(AC)


@pytest.mark.asyncio
async def test_the_room_choice_comes_first(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "radiators", room="auto")
    state = await home.cycle()
    assert state["active_heat_sources"] == "secondary"


@pytest.mark.asyncio
async def test_an_ended_choice_is_automatic_again(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.store.get_settings.return_value["heat_source_choice"] = {"mode": "radiators", "until": time.time() - 1}
    state = await home.cycle()
    assert state["active_heat_sources"] == "secondary"
    assert state["heat_source_choice"] == "auto"
