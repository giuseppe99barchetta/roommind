"""Open valves while the boiler runs, and the boiler's real state."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState
from custom_components.roommind.utils.device_utils import ValveEntities

MONO = "custom_components.roommind.managers.boiler_manager.monotonic"
BOILER = "climate.boiler"
BYPASS = "climate.bypass"
BEDROOM = "climate.bedroom"
LIVING_ROOM = "climate.living_room"
ROOM_VALVES = {"bathroom": [BYPASS], "bedroom": [BEDROOM], "living_room": [LIVING_ROOM]}


def _valve(state="heat", action="heating", temperature=28):
    return SimpleNamespace(state=state, attributes={"temperature": temperature, "hvac_action": action})


def _degree(value):
    return SimpleNamespace(state=str(value), attributes={"min": 0, "max": 100, "step": 1})


class Plant:
    """A boiler that obeys its commands; valves only change when the test says so."""

    def __init__(self, **settings):
        self.settings = {
            "boiler_entity": BOILER,
            "hydraulic_bypass_entities": [BYPASS],
            "hydraulic_bypass_open_temperature": 28,
            "hydraulic_bypass_child_lock": False,
            "boiler_startup_delay_seconds": 30,
            "boiler_shutdown_delay_seconds": 60,
            "boiler_min_run_minutes": 5,
            "boiler_min_off_minutes": 0,  # immediate start; the minimum off time has its own tests
            "boiler_min_demand_rooms": 2,
            "boiler_max_wait_minutes": 0,
            **settings,
        }
        self.states = {
            BOILER: SimpleNamespace(state="off", attributes={}),
            BYPASS: _valve(),
            BEDROOM: _valve(),
            LIVING_ROOM: _valve("off", "idle", 7),
        }
        self.obeys = True
        self.calls = []
        self.pairs = {}
        self.watts = {}
        hass = MagicMock()
        hass.states.get.side_effect = self.states.get
        hass.services.async_call = AsyncMock(side_effect=self._call)
        self.manager = BoilerManager(hass)
        self.siblings = {}
        self.manager._sibling_entities = MagicMock(side_effect=lambda eid, **_: self.siblings.get(eid, []))

    def smart(self, valve, state):
        """Give the valve's device a smart temperature control switch (None: it has no state)."""
        switch = f"switch.{valve.split('.')[1]}_smart"
        self.siblings[valve] = [
            SimpleNamespace(
                domain="switch",
                entity_id=switch,  # renamed: only the unique ID still says what it is
                unique_id="0x1_switch_smart_temperature_control_zigbee2mqtt",
                translation_key=None,
            )
        ]
        self.states.pop(switch, None)
        if state is not None:
            self.states[switch] = SimpleNamespace(state=state, attributes={})

    async def _call(self, domain, service, data, **_):
        self.calls.append((data["entity_id"], data.get("hvac_mode", service)))
        if data["entity_id"] == BOILER and self.obeys:
            self.states[BOILER] = SimpleNamespace(state=data["hvac_mode"], attributes={})

    async def tick(self, t, *demand):
        self.calls.clear()
        with patch(MONO, return_value=float(t)):
            await self.manager.async_reconcile(
                self.settings,
                set(demand),
                {room: len(ROOM_VALVES[room]) for room in demand},
                ROOM_VALVES,
                self.pairs,
                self.watts,
            )

    async def start(self):
        await self.tick(100, "bathroom", "bedroom")
        await self.tick(131, "bathroom", "bedroom")
        assert self.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_only_the_bypass_left_open_stops_the_boiler_before_the_minimum_run():
    """The other valve closed and the boiler ran on with the bypass alone."""
    plant = Plant()
    await plant.start()

    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(160, "bathroom")  # 29 s after the start, the bathroom still wants heat

    assert (BOILER, "off") in plant.calls
    assert plant.manager.state == BoilerState.POSTSTOP
    assert plant.manager.open_valves == {BYPASS}
    assert plant.manager.demand_count == 1
    assert not plant.manager.path_safe


@pytest.mark.asyncio
async def test_one_request_is_enough_while_two_valves_are_open():
    plant = Plant()
    await plant.start()

    await plant.tick(1000, "bedroom")

    assert plant.manager.state == BoilerState.ON
    assert plant.manager.demand_count == 1
    assert plant.manager.open_valves == {BYPASS, BEDROOM}


@pytest.mark.asyncio
async def test_the_bypass_counts_once_when_its_room_wants_heat():
    plant = Plant(boiler_min_demand_rooms=1)
    await plant.tick(100, "bathroom")
    await plant.tick(131, "bathroom")

    assert plant.manager.open_valves == {BYPASS, BEDROOM}
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(160, "bathroom")
    assert len(plant.manager.open_valves) == 1
    assert plant.manager.state != BoilerState.ON


@pytest.mark.asyncio
async def test_two_bypasses_do_not_replace_a_radiator_valve():
    plant = Plant(hydraulic_bypass_entities=[BYPASS, LIVING_ROOM])
    plant.states[LIVING_ROOM] = _valve()
    await plant.start()

    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(160, "bathroom")

    assert plant.manager.open_valves == {BYPASS, LIVING_ROOM}
    assert plant.manager.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_a_long_wait_does_not_start_the_boiler_on_the_bypass_alone():
    plant = Plant(boiler_max_wait_minutes=60)
    plant.states[BEDROOM] = _valve("off", "idle", 7)

    for t in (100, 3700, 4000, 8000):
        await plant.tick(t, "bathroom")
        assert (BOILER, "heat") not in plant.calls
        assert plant.manager.state == BoilerState.OFF  # not even a start that ends in a fault
    assert plant.manager.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
async def test_a_long_wait_still_needs_the_second_valve_to_open():
    plant = Plant(boiler_max_wait_minutes=60)
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bedroom")
    await plant.tick(3701, "bedroom")
    assert plant.manager.state == BoilerState.PREOPENING

    await plant.tick(3740, "bedroom")
    assert (BOILER, "heat") not in plant.calls
    plant.states[BEDROOM] = _valve()
    await plant.tick(3770, "bedroom")
    assert plant.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_a_second_valve_that_never_opens_is_a_fault_without_firing():
    plant = Plant()
    plant.states[BEDROOM] = _valve("heat", "idle", 35)  # heat and setpoint confirmed, nothing more
    for t in (100, 131, 200):
        await plant.tick(t, "bathroom", "bedroom")
        assert (BOILER, "heat") not in plant.calls
    assert plant.manager.state == BoilerState.FAULT
    assert "1" in plant.manager.fault_reason and "2" in plant.manager.fault_reason


@pytest.mark.asyncio
async def test_the_minimum_is_separate_from_the_quorum():
    plant = Plant(boiler_min_open_valves=3)
    plant.states[LIVING_ROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF
    await plant.tick(130, "bedroom", "living_room")
    plant.states[LIVING_ROOM] = _valve()
    await plant.tick(170, "bedroom", "living_room")
    assert plant.manager.state == BoilerState.ON

    plant.states[LIVING_ROOM] = _valve("off", "idle", 7)
    await plant.tick(200, "bedroom", "living_room")
    assert plant.manager.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_minimum_of_one_keeps_the_bypass_confirmation_only():
    plant = Plant(boiler_min_open_valves=1, boiler_min_demand_rooms=1)
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bathroom")
    await plant.tick(131, "bathroom")
    await plant.tick(1000, "bathroom")
    assert plant.manager.state == BoilerState.ON


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unavailable", "unknown", None])
async def test_an_unavailable_valve_is_not_open(state):
    plant = Plant()
    await plant.start()

    if state is None:
        del plant.states[BEDROOM]
    else:
        plant.states[BEDROOM] = _valve(state)  # the last hvac_action is still in the attributes
    await plant.tick(160, "bathroom", "bedroom")

    assert plant.manager.state == BoilerState.POSTSTOP
    assert plant.manager.valve_status[BEDROOM] == "unavailable"
    await plant.tick(400, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_the_bypass_stays_open_during_post_circulation():
    plant = Plant(boiler_min_off_minutes=0)
    await plant.start()
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(200, "bathroom")
    assert plant.manager.state == BoilerState.POSTSTOP

    # someone closes it meanwhile: it is opened again, whatever the demand does
    plant.states[BYPASS] = _valve("off", "idle", 7)
    await plant.tick(230)
    assert (BYPASS, "heat") in plant.calls
    plant.states[BYPASS] = _valve()
    await plant.tick(259)
    assert (BYPASS, "off") not in plant.calls
    await plant.tick(261)
    assert (BYPASS, "off") in plant.calls


@pytest.mark.asyncio
async def test_post_circulation_also_follows_a_fault_and_an_aborted_restart():
    plant = Plant(boiler_min_off_minutes=0)
    await plant.start()
    plant.states[BYPASS] = _valve("auto")
    await plant.tick(160, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.FAULT
    plant.states[BYPASS] = _valve()
    await plant.tick(190)
    assert (BYPASS, "off") not in plant.calls
    await plant.tick(221)
    assert (BYPASS, "off") in plant.calls

    plant = Plant(boiler_min_off_minutes=0)
    await plant.start()
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(200, "bathroom")
    await plant.tick(210, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.PREOPENING
    await plant.tick(220)
    assert plant.manager.state == BoilerState.OFF
    assert (BYPASS, "off") not in plant.calls
    await plant.tick(261)
    assert (BYPASS, "off") in plant.calls


@pytest.mark.asyncio
async def test_a_manual_off_is_noticed_and_not_undone():
    """Thermostat off, RoomMind still said the boiler was on."""
    plant = Plant()
    await plant.start()
    await plant.tick(160, "bathroom", "bedroom")

    plant.states[BOILER].state = "off"
    await plant.tick(190, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.POSTSTOP
    assert not plant.manager.heat_available
    assert (BYPASS, "off") not in plant.calls

    await plant.tick(5000, "bathroom", "bedroom")
    await plant.tick(5030, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.OFF
    assert plant.manager.blocked_reason == "manual_off"
    assert (BOILER, "heat") not in plant.calls

    # only a new request, after all of them ended, may start it again
    await plant.tick(5060)
    await plant.tick(5090, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_a_late_thermostat_report_is_not_a_manual_off():
    plant = Plant()
    plant.obeys = False
    await plant.start()
    await plant.tick(160, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON
    plant.states[BOILER].state = "heat"
    await plant.tick(250, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_an_unavailable_thermostat_is_not_a_manual_off():
    plant = Plant()
    await plant.start()
    await plant.tick(160, "bathroom", "bedroom")
    plant.states[BOILER].state = "unavailable"
    await plant.tick(400, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON
    # nor does it count as off: the valve constraint keeps trying to stop it
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(430, "bathroom")
    assert plant.manager.state == BoilerState.ON
    plant.states[BOILER].state = "heat"
    await plant.tick(460, "bathroom")
    assert plant.manager.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_a_boiler_found_on_is_taken_over_only_with_enough_valves():
    plant = Plant()
    plant.states[BOILER].state = "heat"
    await plant.tick(100, "bedroom")
    assert plant.manager.state == BoilerState.ON
    assert plant.calls == []

    plant = Plant()
    plant.states[BOILER].state = "heat"
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(100, "bathroom")
    assert (BOILER, "off") in plant.calls
    assert (BYPASS, "off") not in plant.calls
    assert plant.manager.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_with_control_off_a_running_boiler_is_left_alone_with_its_bypass():
    plant = Plant(climate_control_active=False)
    plant.states[BOILER].state = "heat"
    await plant.tick(100, "bathroom")
    assert plant.calls == []


@pytest.mark.asyncio
async def test_an_off_the_thermostat_ignores_is_repeated_with_the_bypass_open():
    plant = Plant()
    await plant.start()
    plant.obeys = False
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    await plant.tick(160, "bathroom")
    for t in (190, 400):
        await plant.tick(t)
        assert (BOILER, "off") in plant.calls
        assert (BYPASS, "off") not in plant.calls
    plant.states[BOILER].state = "off"
    await plant.tick(430)
    assert (BYPASS, "off") not in plant.calls  # post-circulation counts from the last OFF
    await plant.tick(461)
    assert (BYPASS, "off") in plant.calls


@pytest.mark.parametrize(
    ("valve", "degrees", "paired", "expected"),
    [
        (_valve(), None, False, "open"),
        (_valve("off", "heating", 7), None, False, "off"),  # stale action
        (_valve("heat", "idle", 35), None, False, "not_heating"),
        (_valve("heat", None, 28), None, False, "no_feedback"),
        (_valve(), (0, 100), False, "opening_limited"),  # says heating, may open 0 %
        (_valve(), ("unknown", 100), False, "position_unknown"),
        (_valve("heat", "idle", 35), (100, 0), True, "open"),  # held at 100 %, reports idle
        (_valve("heat", "idle", 35), (100, 100), True, "not_heating"),
        (_valve("heat", "heating", 35), (5, 95), True, "opening_limited"),
        (_valve("off", "idle", 7), (100, 0), True, "off"),
        (_valve(), (100, "unavailable"), True, "position_unknown"),
    ],
)
def test_what_counts_as_open(valve, degrees, paired, expected):
    plant = Plant()
    plant.states[BEDROOM] = valve
    if degrees:
        plant.states["number.opening"] = _degree(degrees[0])
        plant.states["number.closing"] = _degree(degrees[1])
        if paired:
            plant.manager._valve_entities = {BEDROOM: ValveEntities("number.opening", "number.closing")}
        else:
            plant.manager._sibling_entities = MagicMock(
                return_value=[
                    SimpleNamespace(
                        domain="number", entity_id="number.opening", unique_id="0x1_valve_opening_degree_zigbee2mqtt"
                    )
                ]
            )
    assert plant.manager._valve_state(BEDROOM) == expected


@pytest.mark.parametrize(("rest", "expected"), [(60, "open"), (0, "not_heating")])
def test_the_idle_opening_mode_reads_the_second_degree_as_an_opening(rest, expected):
    plant = Plant()
    plant.states[BEDROOM] = _valve("heat", "idle", 35)
    plant.states["number.opening"] = _degree(60)
    plant.states["number.idle"] = _degree(rest)
    plant.manager._valve_entities = {BEDROOM: ValveEntities("number.opening", "number.idle", True)}
    assert plant.manager._valve_state(BEDROOM) == expected


@pytest.mark.asyncio
async def test_diagnostics_list_open_valves_and_why_others_do_not_count():
    plant = Plant()
    await plant.start()
    info = plant.manager.diagnostics()
    assert info["open_valves"] == 2
    assert info["min_open_valves"] == 2
    assert info["demand_count"] == 2
    assert info["valves"] == {BYPASS: "open", BEDROOM: "open", LIVING_ROOM: "off"}
    assert info["boiler_reported_on"] is True
    assert info["bypass_acknowledged"] is True
    assert info["valves_ok"] is True


SMART_STATES = [
    ("on", "smart_control"),
    ("unavailable", "smart_control_unknown"),
    ("unknown", "smart_control_unknown"),
    (None, "smart_control_unknown"),
]


@pytest.mark.parametrize(("smart", "expected"), [("off", "open"), *SMART_STATES])
@pytest.mark.parametrize("paired", [False, True])
def test_smart_control_decides_the_opening_so_the_valve_does_not_count(smart, expected, paired):
    plant = Plant()
    plant.smart(BEDROOM, smart)
    if paired:
        plant.states["number.opening"] = _degree(100)
        plant.states["number.closing"] = _degree(0)
        plant.manager._valve_entities = {BEDROOM: ValveEntities("number.opening", "number.closing")}
    assert plant.manager._valve_state(BEDROOM) == expected


@pytest.mark.parametrize(("smart", "expected"), SMART_STATES)
@pytest.mark.asyncio
@pytest.mark.parametrize("valve", [BEDROOM, BYPASS])
async def test_smart_control_turned_on_stops_the_boiler_before_the_minimum_run(valve, smart, expected):
    plant = Plant()
    plant.states[LIVING_ROOM] = _valve("off", "idle", 7)
    plant.smart(valve, "off")
    await plant.start()

    if valve == BYPASS:
        plant.states[LIVING_ROOM] = _valve()  # two other open valves do not replace the bypass
    plant.smart(valve, smart)
    await plant.tick(160, "bathroom", "bedroom")

    assert (BOILER, "off") in plant.calls
    assert (BYPASS, "off") not in plant.calls
    assert plant.manager.state == BoilerState.POSTSTOP
    assert plant.manager.diagnostics()["valves"][valve] == expected


@pytest.mark.parametrize(("smart", "expected"), SMART_STATES)
@pytest.mark.asyncio
@pytest.mark.parametrize("valve", [BEDROOM, BYPASS])
@pytest.mark.parametrize("paired", [False, True])
async def test_smart_control_prevents_a_start_even_after_the_long_wait(paired, valve, smart, expected):
    plant = Plant(boiler_max_wait_minutes=60)
    plant.states[BEDROOM] = _valve("off", "idle", 7)
    plant.states[BYPASS] = _valve("off", "idle", 7)
    plant.smart(valve, smart)
    if paired:  # RoomMind can move the degrees, but not turn smart control off
        plant.states["number.opening"] = _degree(100)
        plant.states["number.closing"] = _degree(100)
        plant.pairs = {BEDROOM: ValveEntities("number.opening", "number.closing")}

    for t in (100, 3700, 4000, 8000):
        await plant.tick(t, "bathroom", "bedroom")
        assert (BOILER, "heat") not in plant.calls
        assert plant.manager.state == BoilerState.OFF  # no repeated starts that end in a fault
    assert plant.manager.blocked_reason == "not_enough_valves"
    assert plant.manager.valve_status[valve] == expected

    plant.smart(valve, "off")
    await plant.tick(8030, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_another_open_valve_makes_up_for_one_under_smart_control():
    plant = Plant()
    plant.states[LIVING_ROOM] = _valve()
    await plant.start()
    plant.smart(BEDROOM, "on")
    await plant.tick(160, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON
    assert plant.manager.open_valves == {BYPASS, LIVING_ROOM}


@pytest.mark.asyncio
async def test_minimum_of_one_does_not_check_smart_control():
    plant = Plant(boiler_min_open_valves=1)
    plant.smart(BYPASS, "on")
    await plant.start()
    await plant.tick(160, "bathroom", "bedroom")
    assert plant.manager.state == BoilerState.ON


def test_a_disabled_smart_control_switch_is_found_and_counts_as_unknown():
    """A switch disabled in Home Assistant has no state, but the valve still has the function."""
    plant = Plant()
    manager = BoilerManager(plant.manager.hass)
    switch = SimpleNamespace(
        domain="switch", entity_id="switch.x", unique_id="0x1_switch_smart_temperature_control", translation_key=None
    )
    registry = MagicMock()
    registry.async_get.return_value = SimpleNamespace(device_id="device")

    def entries(_registry, _device_id, include_disabled_entities=False):
        return [switch] if include_disabled_entities else []

    er = "homeassistant.helpers.entity_registry."
    with (
        patch(er + "async_get", return_value=registry),
        patch(er + "async_entries_for_device", side_effect=entries),
    ):
        assert manager._valve_state(BEDROOM) == "smart_control_unknown"
