"""Starting the boiler on valves RoomMind holds through their degrees (the 2026-12-08 failure).

The living room has two TRVs (sala, cucina) under direct valve control; the bathroom TRV is the
bypass. A valve counts as open only from what the device reports: both degrees at least 10 %.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState
from custom_components.roommind.utils.device_utils import ValveEntities

MONO = "custom_components.roommind.managers.boiler_manager.monotonic"
BOILER = "climate.boiler"
BYPASS = "climate.bagno"
SALA = "climate.sala"
CUCINA = "climate.cucina"
ROOM_VALVES = {"bagno": [BYPASS], "sala": [SALA, CUCINA]}


def _number(value):
    return SimpleNamespace(state=str(value), attributes={"min": 0, "max": 100, "step": 1})


class House:
    """The boiler obeys; the valves report what the test sets."""

    def __init__(self, **settings):
        self.settings = {
            "boiler_entity": BOILER,
            "hydraulic_bypass_entities": [BYPASS],
            "hydraulic_bypass_open_temperature": 28,
            "hydraulic_bypass_child_lock": False,
            "boiler_startup_delay_seconds": 30,
            "boiler_shutdown_delay_seconds": 60,
            "boiler_min_run_minutes": 10,
            "boiler_min_off_minutes": 0,
            "boiler_min_demand_rooms": 2,
            "boiler_demand_unit": "valves",
            "boiler_fault_retry_minutes": 5,
            "boiler_max_wait_minutes": 60,
            **settings,
        }
        self.states = {
            BOILER: SimpleNamespace(state="off", attributes={}),
            BYPASS: SimpleNamespace(state="heat", attributes={"temperature": 28, "hvac_action": "heating"}),
        }
        self.pairs = {}
        for valve in (SALA, CUCINA):
            name = valve.split(".")[1]
            self.pairs[valve] = ValveEntities(f"number.{name}_opening", f"number.{name}_closing")
            self.valve(valve, "off")
        self.calls = []
        hass = MagicMock()
        hass.states.get.side_effect = self.states.get
        hass.services.async_call = AsyncMock(side_effect=self._call)
        self.manager = BoilerManager(hass)
        self.manager._sibling_entities = MagicMock(return_value=[])

    def valve(self, valve, mode, opening=100, closing=100):
        """What the TRV reports: its mode and both degrees (100/100 = handed back)."""
        pair = self.pairs[valve]
        self.states[valve] = SimpleNamespace(state=mode, attributes={"hvac_action": "idle"})
        self.states[pair.opening] = _number(opening)
        self.states[pair.closing] = _number(closing)

    async def _call(self, domain, service, data, **_):
        self.calls.append((data["entity_id"], data.get("hvac_mode", service)))
        if data["entity_id"] == BOILER:
            self.states[BOILER] = SimpleNamespace(state=data["hvac_mode"], attributes={})

    async def tick(self, t, *demand):
        with patch(MONO, return_value=float(t)):
            await self.manager.async_reconcile(
                self.settings,
                set(demand),
                {room: len(ROOM_VALVES[room]) for room in demand},
                ROOM_VALVES,
                self.pairs,
                {},
            )

    def fired(self):
        return (BOILER, "heat") in self.calls


@pytest.mark.asyncio
async def test_degrees_held_at_a_low_demand_count_as_closed_and_never_fire():
    """The live failure: 3/97 on both valves, only the bypass counted, fault after 90 s."""
    house = House()
    await house.tick(100, "bagno", "sala")
    assert house.manager.state == BoilerState.PREOPENING
    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 3, 97)

    for t in (130, 160):
        await house.tick(t, "bagno", "sala")
        assert house.manager.state == BoilerState.PREOPENING
    await house.tick(190, "bagno", "sala")

    assert house.manager.state == BoilerState.FAULT
    assert not house.fired()
    assert house.manager.valve_status[SALA] == "opening_limited"
    assert house.manager.fault_reason == "Valvole aperte insufficienti: 1 su 2"


@pytest.mark.asyncio
async def test_one_room_with_two_valves_starts_at_the_floor():
    """The room alone makes the quorum (2 valves + bypass) and its valves at 15/85 count as open."""
    house = House()
    await house.tick(100, "bagno", "sala")
    assert house.manager.demand_count == 3
    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 15, 85)

    await house.tick(130, "bagno", "sala")

    assert house.manager.state == BoilerState.ON
    assert house.manager.open_valves == {BYPASS, SALA, CUCINA}


@pytest.mark.asyncio
async def test_valves_that_confirm_a_few_cycles_late_still_start_it():
    """Zigbee: the degrees reach HA two cycles after the start began; the window is 90 s."""
    house = House()
    await house.tick(100, "bagno", "sala")
    await house.tick(130, "bagno", "sala")  # commanded, not reported yet
    await house.tick(160, "bagno", "sala")
    assert house.manager.state == BoilerState.PREOPENING
    assert not house.fired()
    assert house.manager.diagnostics()["pending_valves"] == {SALA: "off", CUCINA: "off"}

    house.valve(SALA, "heat", 15, 85)
    await house.tick(175, "bagno", "sala")

    assert house.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_a_valve_in_heat_without_its_degrees_is_not_open():
    """Mode heat is a command received, not an opening: the degrees still say 3/97."""
    house = House()
    house.valve(SALA, "heat", 3, 97)
    house.valve(CUCINA, "heat", 3, 97)
    house.states[SALA].attributes["hvac_action"] = "heating"
    await house.tick(100, "bagno", "sala")
    await house.tick(130, "bagno", "sala")

    assert not house.fired()
    assert house.manager.open_valves == {BYPASS}


@pytest.mark.asyncio
async def test_the_fault_retries_on_its_own_and_starts_once_the_valves_open():
    house = House()
    await house.tick(100, "bagno", "sala")
    await house.tick(190, "bagno", "sala")
    assert house.manager.state == BoilerState.FAULT
    diag = house.manager.diagnostics()
    assert diag["fault_reason"] == diag["last_fault_reason"] == "Valvole aperte insufficienti: 1 su 2"
    assert diag["wait_reason"] == "fault"
    with patch(MONO, return_value=250.0):
        assert house.manager.diagnostics()["retry_in_seconds"] == 240

    await house.tick(490, "bagno", "sala")  # fault_retry over: back to OFF, no user needed
    assert house.manager.state == BoilerState.OFF
    diag = house.manager.diagnostics()
    assert diag["fault_reason"] is None  # no longer active
    assert diag["last_fault_reason"] == "Valvole aperte insufficienti: 1 su 2"

    await house.tick(520, "bagno", "sala")
    assert house.manager.state == BoilerState.PREOPENING
    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 15, 85)
    await house.tick(550, "bagno", "sala")
    assert house.manager.state == BoilerState.ON
    assert house.fired()


@pytest.mark.asyncio
async def test_a_valve_that_never_opens_faults_at_most_once_per_retry_and_never_fires():
    house = House()
    faults = 0
    previous = None
    for t in range(100, 100 + 3600, 30):
        await house.tick(t, "bagno", "sala")
        if house.manager.state == BoilerState.FAULT and previous != BoilerState.FAULT:
            faults += 1
        previous = house.manager.state
    assert not house.fired()
    # Each attempt: 5 min in fault, then a start that waits its 90 s window
    assert faults <= 3600 // (300 + 90) + 1


@pytest.mark.asyncio
async def test_a_valve_that_goes_unavailable_does_not_count():
    house = House()
    await house.tick(100, "bagno", "sala")
    house.states[CUCINA] = SimpleNamespace(state="unavailable", attributes={})
    house.states[SALA] = SimpleNamespace(state="unavailable", attributes={})
    await house.tick(130, "bagno", "sala")
    # No valve the start could use: the start stops before its window, no fault, no firing
    assert house.manager.state == BoilerState.OFF
    assert house.manager.wait_reason == "not_enough_valves"
    assert not house.fired()

    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 15, 85)
    await house.tick(160, "bagno", "sala")
    await house.tick(190, "bagno", "sala")
    assert house.manager.state == BoilerState.ON

    house.states[SALA] = SimpleNamespace(state="unavailable", attributes={})
    house.states[CUCINA] = SimpleNamespace(state="unavailable", attributes={})
    house.calls.clear()
    await house.tick(220, "bagno", "sala")  # inside the minimum run: safety first
    assert house.manager.state == BoilerState.POSTSTOP
    assert (BOILER, "off") in house.calls


@pytest.mark.asyncio
async def test_degrees_that_drop_under_the_threshold_while_running_stop_it():
    house = House()
    await house.tick(100, "bagno", "sala")
    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 15, 85)
    await house.tick(130, "bagno", "sala")
    assert house.manager.state == BoilerState.ON

    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 5, 95)  # closed behind RoomMind's back
    await house.tick(160, "bagno", "sala")

    assert house.manager.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_a_restart_during_the_start_waits_the_minimum_off_time_again():
    """After a restart the stop time is unknown: the start counts from the first off report."""
    house = House(boiler_min_off_minutes=10)
    for valve in (SALA, CUCINA):
        house.valve(valve, "heat", 15, 85)
    await house.tick(100, "bagno", "sala")
    assert house.manager.state == BoilerState.OFF
    assert house.manager.wait_reason == "min_off"

    await house.tick(700, "bagno", "sala")
    assert house.manager.state == BoilerState.PREOPENING
    await house.tick(730, "bagno", "sala")
    assert house.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_the_diagnostics_show_what_the_start_waits_for():
    house = House()
    await house.tick(100, "bagno", "sala")
    house.valve(SALA, "heat", 15, 85)
    with patch(MONO, return_value=110.0):
        diag = house.manager.diagnostics()

    assert diag["state"] == "preopening"
    assert diag["wait_reason"] == "starting"
    assert diag["requested_valves"] == [BYPASS, CUCINA, SALA]
    assert diag["start_in_seconds"] == 20
    assert diag["fault_in_seconds"] == 80
    assert diag["retry_in_seconds"] is None
    assert diag["fault_reason"] is None


@pytest.mark.asyncio
async def test_a_single_valve_below_the_quorum_waits_for_more_requests():
    house = House(boiler_max_wait_minutes=0)
    await house.tick(100, "bagno")

    assert house.manager.state == BoilerState.OFF
    assert house.manager.wait_reason == "quorum"

    await house.tick(130)
    assert house.manager.wait_reason is None


@pytest.mark.asyncio
async def test_a_request_withdrawn_during_the_start_aborts_without_firing():
    house = House()
    await house.tick(100, "bagno", "sala")
    await house.tick(115, "bagno")  # the window opened, or the room chose the AC

    assert house.manager.state == BoilerState.OFF
    assert not house.fired()
