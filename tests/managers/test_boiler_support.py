"""Support valves: a lone room starts the boiler with a valve the user lent it (1.38.0).

The bathroom TRV is the only bypass and asks alone, so the minimum of two open valves is out of
reach. The user allowed bedroom and study up to a temperature. The boiler's own rules never change.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.control import direct_valve
from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState
from custom_components.roommind.utils import climate_commands
from custom_components.roommind.utils.device_utils import ValveEntities

MONO = "custom_components.roommind.managers.boiler_manager.monotonic"
BOILER = "climate.boiler"
BYPASS, CAMERA, STUDIO, SALA = "climate.bagno", "climate.camera", "climate.studio", "climate.sala"
ROOMS = {"bagno": [BYPASS], "camera": [CAMERA], "studio": [STUDIO], "sala": [SALA]}
HOUR = 3600
CYCLE = 30


@pytest.fixture(autouse=True)
def _clean():
    direct_valve.clear_valve_cache()
    yield
    direct_valve.clear_valve_cache()
    climate_commands.set_held_devices(set())


class House:
    """Boiler and valves obey unless the test says otherwise; every cycle checks the safety rule."""

    def __init__(self, support=None, **settings):
        self.settings = {
            "boiler_entity": BOILER,
            "hydraulic_bypass_entities": [BYPASS],
            "hydraulic_bypass_open_temperature": 35,
            "hydraulic_bypass_child_lock": True,
            "boiler_startup_delay_seconds": 30,
            "boiler_shutdown_delay_seconds": 120,
            "boiler_min_run_minutes": 10,
            "boiler_min_off_minutes": 0,
            "boiler_min_demand_rooms": 2,
            "boiler_min_open_valves": 2,
            "boiler_fault_retry_minutes": 5,
            "boiler_max_wait_minutes": 60,
            **settings,
        }
        self.support = {CAMERA: None} if support is None else support
        self.rooms = {room: list(valves) for room, valves in ROOMS.items()}
        self.pairs = {}
        self.stuck = set()  # valves that take the command but never report open
        self.states = {BOILER: SimpleNamespace(state="off", attributes={})}
        for valve in (BYPASS, CAMERA, STUDIO, SALA):
            self.valve(valve, "off")
        self.calls = []
        self.t = 0
        self.violations = []
        hass = MagicMock()
        hass.data = {}
        hass.states.get.side_effect = self.states.get
        hass.services.async_call = AsyncMock(side_effect=self._call)
        self.manager = BoilerManager(hass)
        self.manager._sibling_entities = MagicMock(return_value=[])

    def valve(self, eid, mode, temperature=5, **attributes):
        action = "off" if mode == "off" else "heating" if eid not in self.stuck and temperature > 25 else "idle"
        self.states[eid] = SimpleNamespace(
            state=mode,
            attributes={
                "hvac_modes": ["off", "heat"],
                "temperature": temperature,
                "min_temp": 5,
                "max_temp": 35,
                "hvac_action": action,
                **attributes,
            },
        )

    def offline(self, eid):
        self.states[eid] = SimpleNamespace(state="unavailable", attributes={})

    async def _call(self, domain, service, data, **_):
        eid = data["entity_id"]
        self.calls.append((self.t, eid, data.get("hvac_mode", data.get("temperature", data.get("value", service)))))
        state = self.states[eid]
        if domain == "number":
            self.states[eid] = SimpleNamespace(state=str(data["value"]), attributes=state.attributes)
        elif eid == BOILER:
            self.states[eid] = SimpleNamespace(state=data["hvac_mode"], attributes={})
        elif service == "set_hvac_mode":
            modes = state.attributes["hvac_modes"]
            self.valve(eid, data["hvac_mode"], state.attributes["temperature"], hvac_modes=modes)
        else:
            self.valve(eid, state.state, data["temperature"], hvac_modes=state.attributes["hvac_modes"])

    async def tick(self, *demand):
        with patch(MONO, return_value=float(self.t)):
            await self.manager.async_reconcile(
                self.settings,
                set(demand),
                dict.fromkeys(demand, 1),
                self.rooms,
                self.pairs,
                {},
                self.support,
            )
        if self.states[BOILER].state == "heat":
            opened = {e for e in (BYPASS, CAMERA, STUDIO, SALA) if self.is_open(e)}
            if not (BYPASS in opened and len(opened) >= 2):
                self.violations.append((self.t, opened))

    async def run(self, seconds, *demand):
        end = self.t + seconds
        while self.t < end:
            self.t += CYCLE
            await self.tick(*demand)

    def info(self):
        with patch(MONO, return_value=float(self.t)):
            return self.manager.diagnostics()

    def is_open(self, eid):
        return self.states[eid].attributes.get("hvac_action") == "heating"

    def sent(self, eid, value):
        return [t for t, entity, sent in self.calls if entity == eid and sent == value]

    async def started(self, *demand):
        """The boiler runs with the support valve after the bathroom waited an hour."""
        await self.tick(*(demand or ("bagno",)))
        await self.run(HOUR + 60, *(demand or ("bagno",)))
        assert self.manager.state == BoilerState.ON
        return self


@pytest.mark.asyncio
async def test_a_lone_bathroom_gets_the_boiler_after_the_longest_wait():
    house = House()
    await house.tick("bagno")
    await house.run(HOUR - CYCLE, "bagno")
    assert house.calls == []  # AC2: nothing opens early
    assert house.info()["support_in_seconds"] == CYCLE
    assert house.info()["support_candidates"] == {CAMERA: "ready"}

    await house.run(CYCLE, "bagno")
    assert house.manager.state == BoilerState.PREOPENING
    assert house.sent(CAMERA, "heat") == [HOUR]
    assert house.sent(CAMERA, 35) == [HOUR]
    assert house.sent(BOILER, "heat") == []

    await house.run(CYCLE, "bagno")
    assert house.sent(BOILER, "heat") == [HOUR + 30]
    info = house.info()
    assert info["support_open"] == [CAMERA]
    assert info["support_candidates"] == {CAMERA: "open"}
    assert info["support_in_seconds"] is None


@pytest.mark.asyncio
async def test_the_end_of_the_request_stops_the_boiler_before_the_valve_closes():
    house = await House().started()
    fired = house.t
    await house.run(HOUR)
    [stopped] = house.sent(BOILER, "off")
    [closed] = house.sent(CAMERA, "off")
    assert stopped >= fired - CYCLE + 600
    assert closed >= stopped + 120
    assert house.manager.support_valves == set()
    assert house.states[CAMERA].state == house.states[BYPASS].state == "off"
    assert house.violations == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("support", "settings"),
    [
        ({}, {}),  # AC1: nothing chosen
        ({CAMERA: None}, {"boiler_max_wait_minutes": 0}),  # AC8
        ({CAMERA: None}, {"hydraulic_bypass_entities": [BYPASS, CAMERA], "boiler_min_open_valves": 3}),
        ({CAMERA: None}, {"boiler_min_open_valves": 3}),  # one is not enough: none opens
    ],
)
async def test_nothing_opens_without_enough_chosen_valves(support, settings):
    house = House(support, **settings)
    await house.tick("bagno")
    await house.run(3 * HOUR, "bagno")
    assert house.calls == []
    if settings.get("boiler_max_wait_minutes") != 0:
        assert house.manager.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["room_off", "window_open", "no_temperature", "too_warm", "suspended", "cycling"])
async def test_a_room_that_cannot_lend_its_valve_says_why(reason):
    house = House({CAMERA: reason})
    await house.tick("bagno")
    await house.run(2 * HOUR, "bagno")
    assert house.calls == []
    assert house.manager.blocked_reason == "not_enough_valves"  # AC4
    assert house.info()["support_candidates"] == {CAMERA: reason}


@pytest.mark.asyncio
async def test_an_unusable_valve_is_skipped_for_the_next_one():
    house = House({CAMERA: None, STUDIO: None})
    house.offline(CAMERA)
    await house.started()
    assert house.manager.support_valves == {STUDIO}
    assert house.info()["support_candidates"] == {CAMERA: "unavailable", STUDIO: "open"}


@pytest.mark.asyncio
async def test_only_the_missing_valves_open():
    house = House({CAMERA: None, STUDIO: None})
    await house.started()
    assert house.manager.support_valves == {CAMERA}  # the first in the given order

    house = House({CAMERA: None, STUDIO: None}, boiler_min_open_valves=3)
    await house.started()
    assert house.manager.support_valves == {CAMERA, STUDIO}


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["too_warm", "window_open", "room_off"])
async def test_a_limit_during_the_run_stops_the_boiler_first(reason):
    """AC5: after the minimum run, and the valve only after post-circulation."""
    house = await House().started()
    fired = house.sent(BOILER, "heat")[0]
    house.support = {CAMERA: reason}
    await house.run(HOUR // 2, "bagno")
    [stopped] = house.sent(BOILER, "off")
    [closed] = house.sent(CAMERA, "off")
    assert fired + 600 <= stopped <= fired + 660
    assert closed >= stopped + 120
    assert house.violations == []


@pytest.mark.asyncio
async def test_a_limit_closes_the_valve_at_once_when_the_others_suffice():
    house = await House().started()
    house.valve(SALA, "heat", 30)  # the living room asks and opened its own
    house.support = {CAMERA: "too_warm"}
    await house.run(CYCLE, "bagno", "sala")
    assert house.sent(CAMERA, "off") == [house.t]
    await house.run(120, "bagno", "sala")
    assert house.manager.state == BoilerState.ON
    assert house.violations == []


@pytest.mark.asyncio
async def test_a_silent_valve_blocks_the_start_and_rests_for_an_hour():
    """AC6: one attempt per hour and valve, then the next one."""
    house = House({CAMERA: None, STUDIO: None})
    house.stuck = {CAMERA}
    await house.tick("bagno")
    await house.run(HOUR + 90, "bagno")
    assert house.manager.state == BoilerState.FAULT
    assert house.sent(BOILER, "heat") == []
    assert house.sent(CAMERA, "off") == [house.t]
    assert house.info()["support_candidates"][CAMERA] == "paused"
    await house.run(6 * 60, "bagno")
    assert house.manager.state == BoilerState.ON
    assert house.manager.support_valves == {STUDIO}
    assert len(house.sent(CAMERA, "heat")) <= 2  # the opening and its repeat after a minute


@pytest.mark.asyncio
async def test_a_silent_valve_alone_is_moved_once_an_hour():
    house = House()
    house.stuck = {CAMERA}
    await house.tick("bagno")
    await house.run(4 * HOUR, "bagno")
    starts = [t for t in house.sent(CAMERA, 35) if not any(0 < t - o <= 120 for o in house.sent(CAMERA, 35))]
    assert len(starts) == 3
    assert min(b - a for a, b in zip(starts, starts[1:], strict=False)) >= HOUR
    assert house.sent(BOILER, "heat") == []


@pytest.mark.asyncio
async def test_a_valve_lost_while_running_stops_the_boiler_at_once():
    house = await House({CAMERA: None, STUDIO: None}).started()
    house.valve(CAMERA, "heat", 35, hvac_action="idle")
    await house.run(CYCLE, "bagno")
    assert house.sent(BOILER, "off") == [house.t]
    assert house.info()["support_candidates"][CAMERA] == "paused"
    await house.run(600, "bagno")
    assert house.manager.support_valves == {STUDIO}
    assert house.states[CAMERA].state == "off"


@pytest.mark.asyncio
async def test_a_valve_that_drops_out_is_closed_when_it_comes_back():
    """The open fault: offline while it supports, it would stay at 35 °C for good."""
    house = await House().started()
    house.offline(CAMERA)
    await house.run(CYCLE, "bagno")
    assert house.sent(BOILER, "off") == [house.t]
    await house.run(5 * HOUR)
    assert house.manager.support_valves == {CAMERA}  # still owed
    assert house.sent(CAMERA, "off") == []

    house.valve(CAMERA, "heat", 35)
    await house.run(CYCLE)
    assert house.sent(CAMERA, "off") == [house.t]
    await house.run(CYCLE)
    assert house.manager.support_valves == set()


@pytest.mark.asyncio
async def test_a_failed_closing_is_repeated():
    house = await House().started()
    call = house.manager.hass.services.async_call
    working = call.side_effect

    async def failing(domain, service, data, **kwargs):
        if data["entity_id"] == CAMERA:
            raise RuntimeError("zigbee")
        await working(domain, service, data, **kwargs)

    call.side_effect = failing
    await house.run(HOUR)
    assert house.manager.support_valves == {CAMERA}
    call.side_effect = working
    await house.run(90)
    assert house.states[CAMERA].state == "off"
    assert house.manager.support_valves == set()


@pytest.mark.asyncio
async def test_a_late_opening_is_not_mistaken_for_a_closed_valve():
    """The valve still reports off when the start is dropped: it gets its OFF all the same."""
    house = House()
    await house.tick("bagno")
    await house.run(HOUR, "bagno")
    house.valve(CAMERA, "off")  # the opening has not reached it yet
    await house.run(CYCLE)
    assert house.sent(CAMERA, "off") == [house.t]


@pytest.mark.asyncio
async def test_a_dead_bypass_opens_no_support_valve():
    house = House()
    house.offline(BYPASS)
    await house.tick("bagno")
    await house.run(3 * HOUR, "bagno")
    assert house.sent(CAMERA, "heat") == house.sent(BOILER, "heat") == []


@pytest.mark.asyncio
async def test_a_valve_held_at_a_fixed_degree_is_freed_first():
    house = House()
    pair = ValveEntities("number.camera_opening", "number.camera_closing")
    house.pairs = {CAMERA: pair}
    for eid, value in ((pair.opening, 3), (pair.closing, 97)):
        house.states[eid] = SimpleNamespace(state=str(value), attributes={"min": 0, "max": 100, "step": 1})
    direct_valve._valve_sent[CAMERA] = direct_valve._Held(0.0, 3, 18.0, *pair[:2])
    await house.started()
    assert direct_valve.held_opening(CAMERA) is None
    assert (house.states[pair.opening].state, house.states[pair.closing].state) == ("100.0", "100.0")
    assert house.sent(CAMERA, 18.0) == []


@pytest.mark.asyncio
async def test_a_support_room_that_starts_asking_takes_its_valve_over():
    house = await House().started()
    await house.run(120, "bagno", "camera")
    assert house.manager.support_valves == {CAMERA}  # until the room really drives it
    with patch(MONO, return_value=float(house.t)):
        house.manager.hand_over(house.settings, {CAMERA})
    await house.run(120, "bagno", "camera")
    assert house.manager.support_valves == set()
    assert house.sent(CAMERA, "off") == []
    assert house.manager.state == BoilerState.ON


@pytest.mark.asyncio
async def test_climate_control_off_closes_everything_in_order():
    house = await House().started()
    house.settings["climate_control_active"] = False
    house.support = {CAMERA: "room_off"}
    await house.run(HOUR)
    assert house.sent(CAMERA, "off")[0] >= house.sent(BOILER, "off")[0] + 120
    assert house.manager.support_valves == set()
    assert house.violations == []


@pytest.mark.asyncio
@pytest.mark.parametrize("boiler", ["", "switch.new_boiler"])
async def test_a_removed_boiler_is_stopped_before_the_valve_closes(boiler):
    house = await House().started()
    removed = {**house.settings, "boiler_entity": boiler}
    assert house.manager.owned_valves(removed) == {BYPASS, CAMERA}  # no room closes them meanwhile
    house.settings, house.support = removed, {}
    await house.run(HOUR)
    assert house.sent(CAMERA, "off")[0] >= house.sent(BOILER, "off")[0] + 120
    assert house.manager.support_valves == set()
    assert house.violations == []
    assert house.manager._boiler_entity == boiler


@pytest.mark.asyncio
@pytest.mark.parametrize("new", ["", "climate.new_boiler"])
@pytest.mark.parametrize("returns", ["heat", "off"])
@pytest.mark.parametrize("stopping", [False, True])
async def test_a_removed_boiler_that_is_offline_keeps_its_valves_open(new, returns, stopping):
    """Only the connection may be down: the burner can still run, so nothing closes before it reports off."""
    house = await House().started()
    house.states["climate.new_boiler"] = SimpleNamespace(state="off", attributes={})
    if stopping:  # the OFF went out, its confirmation never came
        while not house.sent(BOILER, "off"):
            await house.run(CYCLE)
    house.states[BOILER] = SimpleNamespace(state="unavailable", attributes={})
    house.settings, house.support = {**house.settings, "boiler_entity": new}, {}
    with patch("homeassistant.components.persistent_notification.async_create") as notify:
        await house.run(2 * HOUR, "bagno")
    assert house.sent(CAMERA, "off") == house.sent(BYPASS, "off") == house.sent("climate.new_boiler", "heat") == []
    assert house.manager.owned_valves(house.settings) == {BYPASS, CAMERA}
    assert [call.kwargs["notification_id"] for call in notify.call_args_list] == ["roommind_boiler_unconfirmed"]

    back = house.t
    house.states[BOILER] = SimpleNamespace(state=returns, attributes={})
    with patch("homeassistant.components.persistent_notification.async_dismiss") as dismiss:
        await house.run(HOUR // 2)
    assert "roommind_boiler_unconfirmed" in [call.args[1] for call in dismiss.call_args_list]
    assert house.states[BOILER].state == "off"
    assert house.sent(CAMERA, "off")[0] >= back + 120
    assert house.manager.support_valves == set()
    assert house.manager._boiler_entity == new
    assert house.violations == []


@pytest.mark.asyncio
async def test_a_boiler_seen_off_does_not_hold_the_new_settings_back():
    """Only the valve is missing: it waits for its closing, the settings do not."""
    house = await House().started()
    house.offline(CAMERA)
    await house.run(HOUR // 2)
    house.states[BOILER] = SimpleNamespace(state="unavailable", attributes={})
    house.settings, house.support = {**house.settings, "boiler_entity": ""}, {}
    await house.run(CYCLE)
    assert house.manager._boiler_entity == ""
    house.valve(CAMERA, "heat", 35)
    await house.run(60)
    assert house.states[CAMERA].state == "off"


@pytest.mark.asyncio
async def test_a_deleted_room_keeps_its_valve_until_the_boiler_is_off():
    house = await House().started()
    del house.rooms["camera"]
    house.support = {}
    await house.run(HOUR, "bagno")
    assert house.sent(BOILER, "off")[0] >= house.sent(BOILER, "heat")[0] + 600
    assert house.sent(CAMERA, "off")[0] >= house.sent(BOILER, "off")[0] + 120
    assert house.violations == []


@pytest.mark.asyncio
async def test_a_failed_boiler_off_keeps_the_valve_open():
    house = await House().started()
    call = house.manager.hass.services.async_call
    working = call.side_effect

    async def failing(domain, service, data, **kwargs):
        if data["entity_id"] == BOILER:
            raise RuntimeError("no answer")
        await working(domain, service, data, **kwargs)

    call.side_effect = failing
    house.offline(BYPASS)  # a fault whose OFF does not go through
    await house.run(HOUR, "bagno")
    assert house.sent(CAMERA, "off") == []
    call.side_effect = working
    await house.run(HOUR)
    assert house.sent(CAMERA, "off")[0] >= house.sent(BOILER, "off")[0] + 120


@pytest.mark.asyncio
async def test_a_restart_fires_nothing_without_confirmed_valves():
    """AC9: the boiler still runs, the rooms closed the valve, and nothing is remembered."""
    house = House()
    house.states[BOILER] = SimpleNamespace(state="heat", attributes={})
    await house.tick("bagno")
    assert house.states[BOILER].state == "off"
    await house.run(HOUR - 60, "bagno")
    assert house.sent(BOILER, "heat") == house.sent(CAMERA, "heat") == []


@pytest.mark.asyncio
async def test_a_valve_without_off_goes_to_its_minimum():
    house = House()
    house.valve(CAMERA, "heat", 5, hvac_modes=["heat"])
    await house.started()
    await house.run(HOUR)
    assert house.sent(CAMERA, "off") == []
    assert house.sent(CAMERA, 5)
