"""A start needs enough radiator power on top of the request quorum and the open valves."""

import pytest

from custom_components.roommind.managers.boiler_manager import BoilerState

from .test_boiler_open_valves import BEDROOM, BOILER, BYPASS, LIVING_ROOM, Plant, _valve

WATTS = {BYPASS: 400.0, BEDROOM: 1000.0, LIVING_ROOM: 1600.0}


def _plant(watts=WATTS, **settings):
    plant = Plant(**{"boiler_min_radiator_watts": 1500, **settings})
    plant.watts = dict(watts)
    return plant


@pytest.mark.asyncio
async def test_off_by_default():
    plant = Plant()
    await plant.start()
    assert plant.manager.diagnostics()["min_radiator_watts"] == 0


@pytest.mark.asyncio
async def test_small_radiators_do_not_start_the_boiler():
    plant = _plant()
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF
    assert plant.manager.blocked_reason == "not_enough_power"
    assert plant.manager.diagnostics()["radiator_watts"] == 1400


@pytest.mark.asyncio
async def test_enough_power_starts_it_and_the_bypass_counts_once():
    plant = _plant(boiler_min_radiator_watts=1400)
    await plant.start()
    assert plant.manager.diagnostics()["radiator_watts"] == 1400


@pytest.mark.asyncio
async def test_the_bypass_heats_also_when_its_room_does_not_ask():
    plant = _plant(boiler_min_radiator_watts=2000, boiler_min_demand_rooms=1)
    await plant.tick(100, "living_room")
    assert plant.manager.diagnostics()["radiator_watts"] == 3000  # the bedroom valve is open as well
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(101, "living_room")
    assert plant.manager.diagnostics()["radiator_watts"] == 2000
    assert plant.manager.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_unknown_power_counts_as_none():
    plant = _plant({BEDROOM: 1000.0}, boiler_min_radiator_watts=1400)
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.blocked_reason == "not_enough_power"


@pytest.mark.asyncio
async def test_unavailable_and_smart_valves_give_no_power():
    plant = _plant(boiler_min_radiator_watts=1400, boiler_min_open_valves=1)
    plant.states[BEDROOM] = _valve("unavailable")
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.diagnostics()["radiator_watts"] == 400
    plant.states[BEDROOM] = _valve()
    plant.smart(BEDROOM, "on")
    await plant.tick(101, "bathroom", "bedroom")
    assert plant.manager.diagnostics()["radiator_watts"] == 400
    assert plant.manager.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_power_never_replaces_the_request_quorum():
    plant = _plant(boiler_min_radiator_watts=500, boiler_min_demand_rooms=3)
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF
    assert plant.manager.blocked_reason is None


@pytest.mark.asyncio
async def test_power_never_replaces_the_open_valves():
    plant = _plant(boiler_min_radiator_watts=300, boiler_min_demand_rooms=1)
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bathroom")
    assert plant.manager.state == BoilerState.OFF
    assert plant.manager.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
async def test_a_long_wait_waives_the_power_but_not_the_open_valves():
    plant = _plant(boiler_max_wait_minutes=10)
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF
    await plant.tick(701, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.PREOPENING

    plant = _plant(boiler_max_wait_minutes=10)
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bathroom")
    await plant.tick(701, "bathroom")
    assert plant.manager.state == BoilerState.OFF
    assert plant.manager.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
async def test_less_power_does_not_stop_a_running_boiler():
    plant = _plant(boiler_min_radiator_watts=1400)
    await plant.start()
    plant.watts[BEDROOM] = 100.0
    await plant.tick(200, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON
    assert (BOILER, "off") not in plant.calls
