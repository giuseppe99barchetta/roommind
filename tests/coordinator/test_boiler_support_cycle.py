"""Support valves in full cycles: who may lend one, and the room leaves it alone meanwhile."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.roommind.climate import RoomMindClimate
from custom_components.roommind.managers.boiler_manager import BoilerState
from custom_components.roommind.services.control_preview import build_control_preview
from custom_components.roommind.utils.climate_commands import set_held_devices

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock

BOILER_CLOCK = "custom_components.roommind.managers.boiler_manager.monotonic"
ALERT_CLOCK = "custom_components.roommind.managers.cold_room_manager.monotonic"
SEND = "custom_components.roommind.coordinator.async_send_mold_notification"
DISMISS = "custom_components.roommind.coordinator.dismiss_mold_notification"
BOILER, BATH, BEDROOM, STUDY = "climate.boiler", "climate.bath", "climate.bedroom", "climate.study"
AC = "climate.bedroom_ac"
WINDOW = "binary_sensor.bedroom_window"


def _trv(eid, **extra):
    return {"entity_id": eid, "type": "trv", "role": "auto", "heating_system_type": "radiator", **extra}


class House:
    """A bathroom whose only TRV is the bypass, and a bedroom that may lend its radiator valve."""

    def __init__(self, hass, entry, *, cap=18.5, bedroom=None, rooms=None, **settings):
        self.time = 0
        self.calls = []
        self.states = {eid: self.climate("off") for eid in (BOILER, BATH, BEDROOM, STUDY)}
        self.states[AC] = SimpleNamespace(
            state="off", attributes={"hvac_modes": ["off", "heat", "cool"], "min_temp": 16, "max_temp": 30}
        )
        self.states[WINDOW] = SimpleNamespace(state="off", attributes={})
        self.rooms = {
            "bath": self.room("bath", [_trv(BATH)]),
            "bedroom": self.room(
                "bedroom",
                [
                    _trv(BEDROOM, **({} if cap is None else {"boiler_support_max_temp": cap})),
                    {"entity_id": AC, "type": "ac", "role": "auto"},
                ],
                **{
                    "heat_source_orchestration": True,
                    "heat_source_strategy": "ac_only",
                    "window_sensors": [WINDOW],
                    **(bedroom or {}),
                },
            ),
            **(rooms or {}),
        }
        self.settings = {
            "boiler_entity": BOILER,
            "hydraulic_bypass_entities": [BATH],
            "hydraulic_bypass_open_temperature": 30,
            "boiler_min_off_minutes": 0,
            "boiler_min_run_minutes": 10,
            "boiler_min_demand_rooms": 2,
            "boiler_max_wait_minutes": 60,
            **settings,
        }
        self.temperature("bath", 15.0)
        self.temperature("bedroom", 16.0)
        self.temperature("outdoor", 5.0)
        store = _make_store_mock(self.rooms, self.settings)
        self.settings = store.get_settings.return_value
        store.get_room.side_effect = self.rooms.get
        hass.data = {"roommind": {"store": store}}
        hass.states.get = MagicMock(side_effect=self.states.get)
        hass.services.async_call = AsyncMock(side_effect=self._call)
        self.coordinator = _create_coordinator(hass, entry)
        self.boiler = self.coordinator._boiler_manager

    @staticmethod
    def room(area_id, devices, **extra):
        return {
            **SAMPLE_ROOM,
            "area_id": area_id,
            "schedules": [],
            "humidity_sensor": "",
            "temperature_sensor": f"sensor.{area_id}_temp",
            "thermostats": [d["entity_id"] for d in devices if d["type"] == "trv"],
            "acs": [d["entity_id"] for d in devices if d["type"] == "ac"],
            "devices": devices,
            "heating_system_type": "radiator",
            **extra,
        }

    @staticmethod
    def climate(state, temperature=5):
        action = "off" if state == "off" else "heating" if temperature >= 20 else "idle"
        attributes = {"hvac_modes": ["off", "heat"], "min_temp": 5, "max_temp": 30, "temperature": temperature}
        return SimpleNamespace(state=state, attributes={**attributes, "hvac_action": action})

    def temperature(self, area_id, value):
        eid = "sensor.outdoor_temp" if area_id == "outdoor" else f"sensor.{area_id}_temp"
        self.states[eid] = SimpleNamespace(state=str(value), attributes={"unit_of_measurement": "°C"})

    async def _call(self, domain, service, data, **_):
        eid = data["entity_id"]
        self.calls.append((self.time, eid, data.get("hvac_mode", data.get("temperature"))))
        old = self.states[eid]
        if eid == AC:
            old.state = data.get("hvac_mode", old.state)
        elif domain == "climate":
            self.states[eid] = self.climate(
                data.get("hvac_mode", old.state), data.get("temperature", old.attributes["temperature"])
            )

    async def cycle(self, seconds=30):
        self.time += seconds
        self.calls.clear()
        with (
            patch(BOILER_CLOCK, return_value=float(self.time)),
            patch(ALERT_CLOCK, return_value=float(self.time)),
        ):
            return (await self.coordinator._async_update_data())["rooms"]

    async def running(self):
        """The boiler heats the bathroom with the bedroom's valve."""
        await self.cycle()
        await self.cycle(3600)
        await self.cycle()
        assert self.boiler.state == BoilerState.ON
        assert self.coordinator.support_valves == {BEDROOM}
        return self

    def sent(self, eid):
        return [value for _, entity, value in self.calls if entity == eid]

    @property
    def candidates(self):
        return self.boiler.diagnostics()["support_candidates"]


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["ac_only", "auto"])
async def test_the_room_never_closes_its_support_valve(hass, mock_config_entry, strategy):
    """AC7, for a room whose AC heats and for one that is idle below its limit."""
    bedroom = {"heat_source_strategy": strategy}
    if strategy == "auto":
        bedroom["comfort_heat"] = 15.0  # warm enough: the room itself asks for nothing
    house = await House(hass, mock_config_entry, bedroom=bedroom).running()
    for _ in range(10):
        rooms = await house.cycle()
        assert house.sent(BEDROOM) == []
        assert house.boiler.state == BoilerState.ON
    [entry] = [e for e in rooms["bedroom"]["device_chain"] if e["entity_id"] == BEDROOM]
    assert entry["boiler_support"] is True
    assert (entry["requested"], entry["wait"]) == ("idle", None)

    house.temperature("bath", 23.0)
    for _ in range(40):
        await house.cycle()
    assert house.coordinator.support_valves == set()
    assert house.states[BEDROOM].state == "off"


@pytest.mark.asyncio
async def test_without_a_limit_nothing_changes(hass, mock_config_entry):
    house = House(hass, mock_config_entry, cap=None)
    await house.cycle()
    for seconds in (3600, 30, 30, 3600):
        await house.cycle(seconds)
        assert {eid for _, eid, _ in house.calls} <= {AC}
    assert house.candidates == {}
    assert house.boiler.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
async def test_climate_control_off_still_ends_with_a_closed_valve(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    house.settings["climate_control_active"] = False
    for _ in range(40):
        await house.cycle()
    assert (house.states[BOILER].state, house.states[BEDROOM].state) == ("off", "off")
    assert house.coordinator.support_valves == set()


@pytest.mark.asyncio
async def test_a_removed_boiler_leaves_no_room_closing_the_valves(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    house.settings["boiler_entity"] = ""
    await house.cycle()
    assert house.sent(BATH) == house.sent(BEDROOM) == []
    for _ in range(40):
        await house.cycle()
    assert (house.states[BOILER].state, house.states[BEDROOM].state) == ("off", "off")


IDLE_BEDROOM = {"heat_source_orchestration": False, "heat_source_strategy": "auto", "comfort_heat": 15.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("control_off_before", [True, False])
async def test_a_request_does_not_forget_a_valve_that_is_offline(hass, mock_config_entry, control_off_before):
    """The room asks while its valve is away, so it cannot take it over: the closing stays owed."""
    house = await House(hass, mock_config_entry, bedroom=IDLE_BEDROOM).running()
    house.temperature("bedroom", 12.0)
    house.states[BEDROOM] = SimpleNamespace(state="unavailable", attributes={})
    await house.cycle()
    assert "bedroom" in house.boiler.demand_rooms
    assert house.coordinator.support_valves == {BEDROOM}
    if control_off_before:
        house.settings["climate_control_active"] = False
    for _ in range(4):
        await house.cycle()
    house.states[BEDROOM] = house.climate("heat", 30)
    if not control_off_before:
        await house.cycle()  # it answers again, but its room has not commanded it yet
        assert house.coordinator.support_valves == {BEDROOM}
        house.settings["climate_control_active"] = False
    for _ in range(25):
        await house.cycle()
    assert house.states[BEDROOM].state == "off"
    assert house.coordinator.support_valves == set()


@pytest.mark.asyncio
async def test_a_request_takes_an_answering_valve_over_without_closing_it(hass, mock_config_entry):
    house = await House(hass, mock_config_entry, bedroom=IDLE_BEDROOM).running()
    house.temperature("bedroom", 12.0)
    sent = []
    for _ in range(5):
        await house.cycle()
        sent += house.sent(BEDROOM)
    assert "off" not in sent
    assert house.coordinator.support_valves == set()
    assert house.boiler.state == BoilerState.ON


async def _handover(hass, entry, **settings):
    """The bedroom started to ask this cycle, and has not commanded its valve yet."""
    house = await House(hass, entry, bedroom=IDLE_BEDROOM, **settings).running()
    house.temperature("bedroom", 14.0)
    await house.cycle()
    assert "bedroom" in house.boiler.demand_rooms
    assert house.sent(BEDROOM) == []
    return house


def _interrupt(house, how):
    if how == "off":
        house.rooms["bedroom"]["room_hvac_mode"] = "off"
    elif how == "disabled":
        house.rooms["bedroom"]["climate_control_enabled"] = False
    elif how == "window":
        house.states[WINDOW].state = "on"
    else:
        house.temperature("bedroom", 17.9)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["off", "disabled", "window", "warm"])
async def test_a_request_dropped_during_the_handover_closes_nothing_early(hass, mock_config_entry, how):
    """Bath and bedroom are the only open valves: the boiler stops and cools before the bedroom closes."""
    house = await _handover(hass, mock_config_entry)
    _interrupt(house, how)
    await house.cycle()
    assert house.sent(BEDROOM) == []
    assert house.coordinator.support_valves == {BEDROOM}
    house.temperature("bath", 23.0)
    commands = []
    for _ in range(40):
        await house.cycle()
        commands += house.calls
    [stopped] = [t for t, eid, value in commands if (eid, value) == (BOILER, "off")]
    closing = [(t, value) for t, eid, value in commands if eid == BEDROOM]
    assert closing and min(t for t, _ in closing) >= stopped + 60
    assert house.states[BEDROOM].state == "off"
    assert house.coordinator.support_valves == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("still_asking", [True, False])
@pytest.mark.parametrize("new", ["", "climate.new_boiler"])
async def test_a_boiler_removed_offline_during_the_handover_keeps_both_valves(
    hass, mock_config_entry, still_asking, new
):
    house = await _handover(hass, mock_config_entry)
    if not still_asking:
        _interrupt(house, "off")
    house.states["climate.new_boiler"] = house.climate("off")
    house.settings["boiler_entity"] = new
    house.states[BOILER] = SimpleNamespace(state="unavailable", attributes={})
    for _ in range(40):
        await house.cycle()
        assert house.sent(BEDROOM) == house.sent(BATH) == house.sent("climate.new_boiler") == []
    back = house.time
    house.states[BOILER] = house.climate("off")
    for _ in range(2):
        await house.cycle()
        assert house.sent(BEDROOM) == house.sent(BATH) == []
    assert house.time < back + 90
    if not still_asking:
        for _ in range(10):
            await house.cycle()
        assert house.states[BEDROOM].state == "off"
        assert house.coordinator.support_valves == set()


@pytest.mark.asyncio
async def test_a_manual_off_during_the_handover_leaves_the_valve(hass, mock_config_entry):
    house = await _handover(hass, mock_config_entry)
    entity = RoomMindClimate(house.coordinator, "bedroom")
    entity.hass = hass
    house.calls.clear()
    await entity._async_apply_manual_hvac_mode("off", 20, 24)
    assert house.sent(BEDROOM) == []


@pytest.mark.asyncio
async def test_a_request_that_goes_on_ends_the_protection_at_once(hass, mock_config_entry):
    """The room drives its valve in the next cycle; after that it is an ordinary radiator valve."""
    house = await _handover(hass, mock_config_entry)
    await house.cycle()
    assert "off" not in house.sent(BEDROOM)
    for _ in range(5):
        assert house.coordinator.support_valves == set()
        await house.cycle()
        assert "off" not in house.sent(BEDROOM)
    assert house.boiler.state == BoilerState.ON


@pytest.mark.asyncio
async def test_a_request_after_the_stop_waits_with_a_closed_valve(hass, mock_config_entry):
    """No heat to hand over any more: the valve closes after post-circulation, then the room waits for a start."""
    house = await House(hass, mock_config_entry, bedroom=IDLE_BEDROOM).running()
    house.temperature("bath", 23.0)
    while house.boiler.state == BoilerState.ON:
        await house.cycle()
    stopped = house.time
    house.temperature("bedroom", 14.0)
    closed = []
    for _ in range(10):
        await house.cycle()
        closed += [t for t, eid, value in house.calls if (eid, value) == (BEDROOM, "off")]
    assert closed and closed[0] >= stopped + 60
    assert house.states[BEDROOM].state == "off"
    assert house.coordinator.support_valves == set()


@pytest.mark.asyncio
async def test_a_deleted_room_does_not_cut_the_run(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    room = house.rooms.pop("bedroom")
    pending = house.coordinator._pending_shutdowns
    pending.queue("bedroom", room["devices"], 0.0)
    await house.cycle()
    assert house.sent(BEDROOM) == []  # the boiler manager closes it, in its order
    assert house.boiler.state == BoilerState.ON
    for _ in range(40):
        await house.cycle()
    assert (house.states[BOILER].state, house.states[BEDROOM].state) == ("off", "off")


@pytest.mark.asyncio
async def test_a_support_valve_is_not_exercised(hass, mock_config_entry):
    house = await House(hass, mock_config_entry, valve_protection_enabled=True).running()
    house.coordinator._valve_manager.should_run_cycle_check = lambda: True
    house.coordinator._valve_manager._cycling.clear()
    house.coordinator._valve_manager._last_actuation = {BEDROOM: 0, BATH: 9e12}
    await house.cycle()
    assert house.sent(BEDROOM) == []
    assert not house.coordinator._valve_manager.is_entity_cycling(BEDROOM)


@pytest.mark.asyncio
async def test_the_room_learns_nothing_from_the_loan_and_an_hour_after(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    training = house.coordinator._ekf_training
    with patch.object(training, "process") as process:
        await house.cycle()
        assert {call.kwargs["area_id"] for call in process.call_args_list} == {"bath"}
        with patch.object(type(house.coordinator), "support_valves", set()):
            await house.cycle()  # given back, the radiator is still warm
            assert {call.kwargs["area_id"] for call in process.call_args_list} == {"bath"}
            house.coordinator._support_heat_until["bedroom"] -= 3700
            await house.cycle()
        assert "bedroom" in {call.kwargs["area_id"] for call in process.call_args_list}


async def _candidate(house):
    await house.cycle()
    return house.candidates[BEDROOM]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bedroom", "settings", "expected"),
    [
        ({}, {}, "ready"),
        ({"climate_control_enabled": False}, {}, "room_off"),
        ({"is_outdoor": True}, {}, "room_off"),
        ({"room_hvac_mode": "off"}, {}, "room_off"),
        ({}, {"climate_control_active": False}, "room_off"),
    ],
)
async def test_which_room_may_lend_its_valve(hass, mock_config_entry, bedroom, settings, expected):
    assert await _candidate(House(hass, mock_config_entry, bedroom=bedroom, **settings)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("temp", "expected"), [(18.0, "ready"), (18.1, "too_warm"), (28.0, "room_off")])
async def test_it_opens_only_half_a_degree_below_the_limit(hass, mock_config_entry, temp, expected):
    house = House(hass, mock_config_entry)  # 28: the bedroom's AC cools
    house.temperature("outdoor", 5.0 if temp < 20 else 30.0)
    house.temperature("bedroom", temp)
    assert await _candidate(house) == expected


@pytest.mark.asyncio
async def test_an_open_window_a_dead_sensor_a_hold_and_an_exercise_exclude_it(hass, mock_config_entry):
    house = House(hass, mock_config_entry)
    house.states[WINDOW].state = "on"
    assert await _candidate(house) == "window_open"
    house.states[WINDOW].state = "off"
    assert await _candidate(house) == "ready"

    set_held_devices({BEDROOM})
    try:
        assert house.coordinator._boiler_support_candidates(house.rooms, house.coordinator.rooms, house.settings) == {
            BEDROOM: "suspended"
        }
    finally:
        set_held_devices(set())
    house.coordinator._valve_manager._cycling[BEDROOM] = 9e12
    assert await _candidate(house) == "cycling"
    house.coordinator._valve_manager._cycling.clear()

    with patch.object(house.coordinator, "_room_sensor_is_stale", return_value=True):
        assert await _candidate(house) == "no_temperature"
    house.states["sensor.bedroom_temp"].state = "unavailable"  # the last reading is still remembered
    assert await _candidate(house) == "no_temperature"

    # The sensor in the valve, beside the radiator, is not enough
    house.states[BEDROOM].attributes["current_temperature"] = 16.0
    room = {**house.rooms["bedroom"], "temperature_sensor": ""}
    state = {"commanded_mode": "idle"}
    candidates = house.coordinator._boiler_support_candidates({"bedroom": room}, {"bedroom": state}, house.settings)
    assert candidates == {BEDROOM: "no_temperature"}


@pytest.mark.asyncio
async def test_a_lost_sensor_opens_nothing(hass, mock_config_entry):
    house = House(hass, mock_config_entry)
    await house.cycle()
    house.states["sensor.bedroom_temp"].state = "unavailable"
    for seconds in (3600, 30, 30):
        await house.cycle(seconds)
        assert house.sent(BEDROOM) == house.sent(BOILER) == []
    assert house.boiler.blocked_reason == "not_enough_valves"


@pytest.mark.asyncio
async def test_a_sensor_lost_during_the_run_stops_the_boiler_first(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    fired = house.time
    house.states["sensor.bedroom_temp"].state = "unavailable"
    sent = []
    for _ in range(40):
        await house.cycle()
        sent += [call for call in house.calls if call[2] == "off" and call[1] in (BOILER, BEDROOM)]
    assert [eid for _, eid, _ in sent] == [BOILER, BEDROOM]
    assert sent[0][0] >= fired + 600
    assert sent[1][0] >= sent[0][0] + 60


@pytest.mark.asyncio
async def test_the_limit_itself_ends_a_running_loan(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    house.temperature("bedroom", 18.4)  # above the start margin, below the limit
    await house.cycle()
    assert house.candidates == {BEDROOM: "open"}
    house.temperature("bedroom", 18.5)
    await house.cycle()
    assert house.candidates == {BEDROOM: "too_warm"}
    assert house.boiler.state == BoilerState.ON  # its minimum run comes first


def test_the_preferred_valve_comes_first(hass, mock_config_entry):
    """Below its own target, then the dampest wall, then the widest margin, then the name."""
    caps = {"warm": 25, "dry": 25, "damp": 18, "narrow": 18, "wide": 20, "alike": 20}
    states = {
        "warm": {"heat_target": 15.0, "mold_surface_rh": 90.0},
        "dry": {"heat_target": 20.0, "mold_surface_rh": 50.0},
        "damp": {"heat_target": 20.0, "mold_surface_rh": 80.0},
        "narrow": {"heat_target": 20.0, "mold_surface_rh": 60.0},
        "wide": {"heat_target": 20.0, "mold_surface_rh": 60.0},
        "alike": {"heat_target": 20.0, "mold_surface_rh": 60.0},
    }
    rooms = {a: House.room(a, [_trv(f"climate.{a}", boiler_support_max_temp=cap)]) for a, cap in caps.items()}
    house = House(hass, mock_config_entry, rooms=rooms)
    for area_id in caps:
        house.temperature(area_id, 16.0)
    ranked = house.coordinator._boiler_support_candidates(rooms, states, house.settings)
    assert list(ranked) == [f"climate.{a}" for a in ("damp", "alike", "wide", "narrow", "dry", "warm")]
    assert set(ranked.values()) == {None}


@pytest.mark.asyncio
async def test_turning_the_room_off_by_hand_leaves_the_valve_to_the_boiler(hass, mock_config_entry):
    house = await House(hass, mock_config_entry).running()
    house.calls.clear()
    entity = RoomMindClimate(house.coordinator, "bedroom")
    await entity._async_apply_manual_hvac_mode("off", 21.0, 24.0)
    await entity._async_apply_manual_hvac_mode("heat", 17.0, 24.0)
    await entity._async_apply_manual_temperature(HVACMode.HEAT, 17.0, 24.0)
    assert house.sent(BEDROOM) == []
    assert house.sent(AC)


@pytest.mark.asyncio
async def test_the_preview_shows_the_support_valves(hass, mock_config_entry):
    house = House(hass, mock_config_entry)
    await house.cycle()
    preview = build_control_preview(hass, house.settings, house.rooms, house.coordinator)["boiler"]
    assert preview["support_candidates"] == {BEDROOM: "ready"}
    assert preview["support_open"] == []
    assert 0 <= preview["support_in_seconds"] <= 3600


# --- The alert for a boiler that does not come on -------------------------------------------------


async def _alerts(house, *hours):
    """Messages sent in cycles at these hours."""
    with patch(SEND, AsyncMock()) as send:
        for hour in hours:
            await house.cycle(hour * 3600 - house.time)
        return [call for call in send.call_args_list if call.kwargs["tag_suffix"] == "boiler_stopped"]


@pytest.mark.asyncio
async def test_a_boiler_that_stays_off_is_reported_after_six_hours(hass, mock_config_entry):
    target = {"entity_id": "notify.phone", "person_entity": "person.me", "notify_when": "home_only"}
    house = House(hass, mock_config_entry, cap=None, mold_notification_targets=[target])
    hass.config.language = "it"
    house.rooms["bath"]["display_name"] = "Bagno"
    assert await _alerts(house, 0, 3, 5.9) == []
    [alert] = await _alerts(house, 6, 6.1, 17)
    assert alert.kwargs["title"] == "RoomMind: caldaia ferma"
    assert alert.kwargs["message"] == (
        "Aspettano calore da almeno 6 ore: Bagno. Motivo: non si aprono abbastanza valvole."
    )
    assert alert.args[2] == [{**target, "notify_when": "always"}]
    assert len(await _alerts(house, 18.1)) == 1  # again after twelve hours


@pytest.mark.asyncio
async def test_the_alert_says_why_no_support_valve_helps(hass, mock_config_entry):
    house = House(hass, mock_config_entry, boiler_alert_minutes=90)
    hass.config.language = "en"
    house.temperature("bedroom", 19.0)
    house.states[BEDROOM].attributes["friendly_name"] = "Bedroom valve"
    [alert] = await _alerts(house, 0, 1.5)
    assert alert.kwargs["message"] == (
        "Waiting for heat for at least 90 minutes: Bath. Reason: not enough valves can open. "
        "Support valves: Bedroom valve (room already warm)."
    )


@pytest.mark.asyncio
async def test_failed_starts_do_not_restart_the_time(hass, mock_config_entry):
    """AC10: the valves open for each retry, the boiler never comes on."""
    house = House(hass, mock_config_entry, cap=None, boiler_min_open_valves=1, boiler_min_demand_rooms=1)
    hass.config.language = "en"
    working = hass.services.async_call.side_effect

    async def deaf_bypass(domain, service, data, **kwargs):
        if data["entity_id"] != BATH:
            await working(domain, service, data, **kwargs)

    hass.services.async_call.side_effect = deaf_bypass
    seen = set()
    alerts = []
    with patch(SEND, AsyncMock()) as send:
        while house.time <= 6 * 3600 + 600:
            await house.cycle()
            seen.add(house.boiler.state)
        alerts = [c for c in send.call_args_list if c.kwargs["tag_suffix"] == "boiler_stopped"]
    assert {BoilerState.PREOPENING, BoilerState.FAULT} <= seen
    assert BoilerState.ON not in seen
    assert len(alerts) == 1
    assert "Reason: the start failed." in alerts[0].kwargs["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["on", "warm", "off", "muted"])
async def test_the_alert_is_taken_back(hass, mock_config_entry, ends):
    house = House(hass, mock_config_entry, cap=None)
    assert len(await _alerts(house, 0, 6)) == 1
    if ends == "on":
        house.boiler.state = BoilerState.ON
        house.boiler._on_since = float(house.time)
        house.states[BOILER].state = "heat"
        for eid in (BATH, BEDROOM):
            house.states[eid] = house.climate("heat", 30)
        house.rooms["bedroom"]["heat_source_strategy"] = "radiators_only"
    elif ends == "warm":
        house.temperature("bath", 23.0)
    elif ends == "off":
        house.settings["boiler_alert_minutes"] = 0
    else:
        house.settings["mold_notifications_enabled"] = False
    with patch(DISMISS) as dismiss:
        await house.cycle()
    assert ("_house", "boiler_stopped") in [call.args[1:] for call in dismiss.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [{"boiler_alert_minutes": 0}, {"boiler_entity": ""}])
async def test_the_alert_can_be_off(hass, mock_config_entry, settings):
    house = House(hass, mock_config_entry, cap=None, **settings)
    assert await _alerts(house, 0, 6, 24) == []


@pytest.mark.asyncio
async def test_a_failed_alert_does_not_stop_the_cycle(hass, mock_config_entry):
    house = House(hass, mock_config_entry, cap=None)
    with patch(SEND, AsyncMock(side_effect=RuntimeError)):
        await house.cycle()
        assert "bath" in await house.cycle(7 * 3600)
