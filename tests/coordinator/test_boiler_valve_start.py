"""Room control while the boiler starts: valves RoomMind holds stay above the boiler's minimum.

2026-12-08: the room held its valves at 3 % (its power fraction) as soon as the start began; the
boiler counted them closed, faulted after 90 s, and the room then closed them for the fault.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.control import direct_valve
from custom_components.roommind.managers.boiler_manager import BoilerState

from ..conftest import make_mock_states_get
from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock

AREA = "living_room_abc12345"
TRV = "climate.living_room"
AC = "climate.living_ac"
OPENING, CLOSING = "number.living_room_valve_opening_degree", "number.living_room_valve_closing_degree"
NUMBER = {"min": 0, "max": 100, "step": 1}
BOILER = {
    "outdoor_temp_sensor": "sensor.outdoor_temp",
    "boiler_entity": "climate.boiler",
    "hydraulic_bypass_entities": ["climate.bypass"],
}
EVALUATE = "custom_components.roommind.coordinator.MPCController.async_evaluate"


def _room(**extra):
    return {
        **SAMPLE_ROOM,
        "devices": [
            {
                "entity_id": TRV,
                "type": "trv",
                "role": "auto",
                "heating_system_type": "",
                "valve_opening_entity": OPENING,
                "valve_closing_entity": CLOSING,
            }
        ],
        **extra,
    }


def _setup(hass, mock_config_entry, room, settings, *, extra=None, **states):
    store = _make_store_mock({AREA: room}, settings)
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(
            temp="17.0",
            humidity="50.0",
            extra={OPENING: ("100", NUMBER), CLOSING: ("100", NUMBER), **(extra or {})},
            **states,
        )
    )
    return coordinator, store


def _degrees(hass):
    return [
        (c.args[2]["entity_id"], c.args[2]["value"])
        for c in hass.services.async_call.call_args_list
        if c.args[1] == "set_value"
    ]


async def _process(coordinator, room, store, pf):
    with patch(EVALUATE, AsyncMock(return_value=("heating", pf))):
        return await coordinator._async_process_room(room, store.get_settings(), [])


@pytest.mark.parametrize("state", [BoilerState.PREOPENING, BoilerState.ON])
@pytest.mark.asyncio
async def test_a_low_demand_holds_the_valve_at_the_boilers_floor(hass, mock_config_entry, state):
    room = _room()
    coordinator, store = _setup(hass, mock_config_entry, room, BOILER)
    coordinator._boiler_manager.state = state

    result = await _process(coordinator, room, store, 0.03)

    assert result["boiler_wait"] is False
    assert _degrees(hass) == [(OPENING, 15.0), (CLOSING, 85.0)]
    # The start is not undone by room control: no OFF to the valve it needs
    assert {"entity_id": TRV, "hvac_mode": "off"} not in [c.args[2] for c in hass.services.async_call.call_args_list]


@pytest.mark.asyncio
async def test_while_running_a_higher_demand_stays_proportional(hass, mock_config_entry):
    room = _room()
    coordinator, store = _setup(hass, mock_config_entry, room, BOILER)
    coordinator._boiler_manager.state = BoilerState.ON

    await _process(coordinator, room, store, 0.56)

    assert _degrees(hass) == [(OPENING, 56.0), (CLOSING, 44.0)]


@pytest.mark.asyncio
async def test_without_a_boiler_a_low_demand_is_held_as_it_is(hass, mock_config_entry):
    room = _room()
    coordinator, store = _setup(hass, mock_config_entry, room, {"outdoor_temp_sensor": "sensor.outdoor_temp"})

    await _process(coordinator, room, store, 0.03)

    assert _degrees(hass) == [(OPENING, 3.0), (CLOSING, 97.0)]


@pytest.mark.asyncio
async def test_a_fault_closes_the_valve_and_says_why(hass, mock_config_entry):
    room = _room()
    coordinator, store = _setup(hass, mock_config_entry, room, BOILER)
    boiler = coordinator._boiler_manager
    boiler.state, boiler.wait_reason, boiler.fault_reason = BoilerState.FAULT, "fault", "Valvole aperte insufficienti"
    boiler.valve_status = {TRV: "opening_limited"}
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 15, 21.0, OPENING, CLOSING)

    result = await _process(coordinator, room, store, 0.03)

    assert result["boiler_wait"] is True
    assert result["boiler_wait_reason"] == "fault"
    [entry] = result["device_chain"]
    assert entry["wait"] == "boiler_waiting"
    assert entry["wait_detail"] == "fault"
    assert entry["opening"] is None  # handed back
    assert entry["boiler_valve"] == "opening_limited"


@pytest.mark.asyncio
async def test_the_device_chain_shows_the_held_opening(hass, mock_config_entry):
    room = _room()
    coordinator, store = _setup(hass, mock_config_entry, room, BOILER)
    coordinator._boiler_manager.state = BoilerState.PREOPENING

    result = await _process(coordinator, room, store, 0.03)

    [entry] = result["device_chain"]
    assert entry["opening"] == 15
    assert result["boiler_wait_reason"] is None


@pytest.mark.asyncio
async def test_a_window_opening_during_the_start_releases_the_valve(hass, mock_config_entry):
    room = _room(window_sensors=["binary_sensor.living_room_window"], window_open_delay=0)
    coordinator, store = _setup(
        hass, mock_config_entry, room, BOILER, window_sensors={"binary_sensor.living_room_window": "on"}
    )
    coordinator._boiler_manager.state = BoilerState.PREOPENING
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 15, 21.0, OPENING, CLOSING)

    result = await coordinator._async_process_room(room, store.get_settings(), [])

    assert result["window_open"] is True
    assert (OPENING, 15.0) not in _degrees(hass)
    assert direct_valve.held_opening(TRV) is None
    assert coordinator._boiler_demand_rooms({AREA: result}, {AREA: room}, store.get_settings()) == set()


@pytest.mark.asyncio
async def test_choosing_the_ac_releases_the_radiator_and_radiators_take_it_back(hass, mock_config_entry):
    room = _room(
        acs=[AC],
        heat_source_orchestration=True,
        heat_source_choice={"mode": "ac", "until": None},
    )
    room["devices"].append({"entity_id": AC, "type": "ac", "role": "auto", "heating_system_type": ""})
    ac_state = ("off", {"hvac_modes": ["off", "heat", "cool"], "min_temp": 16, "max_temp": 30})
    settings = {**BOILER, "heat_source_min_switch_minutes": 0}
    trv_state = ("off", {"hvac_modes": ["off", "heat"], "min_temp": 5, "max_temp": 30})
    coordinator, store = _setup(hass, mock_config_entry, room, settings, extra={AC: ac_state, TRV: trv_state})
    coordinator.outdoor_temp_effective = 8.0
    coordinator._boiler_manager.state = BoilerState.PREOPENING

    result = await _process(coordinator, room, store, 0.03)
    assert (OPENING, 15.0) not in _degrees(hass)
    assert coordinator._boiler_demand_rooms({AREA: result}, {AREA: room}, store.get_settings()) == set()

    room["heat_source_choice"] = {"mode": "radiators", "until": None}
    hass.services.async_call.reset_mock()
    result = await _process(coordinator, room, store, 0.03)
    assert _degrees(hass) == [(OPENING, 15.0), (CLOSING, 85.0)]
    assert coordinator._boiler_demand_rooms({AREA: result}, {AREA: room}, store.get_settings()) == {AREA}


@pytest.mark.asyncio
async def test_the_boiler_and_an_ac_heat_two_rooms_at_once(hass, mock_config_entry):
    """Radiators on the running boiler in one room, the AC in another, in the same cycle."""
    radiator_room = _room()
    ac_room = {
        **SAMPLE_ROOM,
        "area_id": "studio",
        "thermostats": [],
        "acs": ["climate.studio_ac"],
        "devices": [{"entity_id": "climate.studio_ac", "type": "ac", "role": "auto", "heating_system_type": ""}],
    }
    ac_state = ("off", {"hvac_modes": ["off", "heat", "cool"], "min_temp": 16, "max_temp": 30})
    coordinator, store = _setup(hass, mock_config_entry, radiator_room, BOILER, extra={"climate.studio_ac": ac_state})
    coordinator._boiler_manager.state = BoilerState.ON

    await _process(coordinator, radiator_room, store, 0.4)
    await _process(coordinator, ac_room, store, 0.4)

    calls = [c.args[2] for c in hass.services.async_call.call_args_list]
    assert (OPENING, 40.0) in _degrees(hass)
    assert {"entity_id": "climate.studio_ac", "hvac_mode": "heat"} in calls


@pytest.mark.parametrize(("state", "expected"), [(BoilerState.PREOPENING, 0.03), (BoilerState.ON, 0.15)])
def test_no_heat_is_learned_from_the_floor_before_the_boiler_runs(hass, mock_config_entry, state, expected):
    room = _room()
    coordinator, _ = _setup(
        hass,
        mock_config_entry,
        room,
        BOILER,
        extra={TRV: ("heat", {"hvac_modes": ["off", "heat"], "hvac_action": "idle"})},
    )
    coordinator._boiler_manager.state = state
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 15, 21.0, OPENING, CLOSING)

    assert coordinator._delivered_training_power(room, "heating", 0.03, None) == pytest.approx(expected)


def test_without_a_boiler_the_held_opening_is_learned(hass, mock_config_entry):
    room = _room()
    coordinator, _ = _setup(
        hass,
        mock_config_entry,
        room,
        {"outdoor_temp_sensor": "sensor.outdoor_temp"},
        extra={TRV: ("heat", {"hvac_modes": ["off", "heat"], "hvac_action": "idle"})},
    )
    direct_valve._valve_sent[TRV] = direct_valve._Held(0.0, 15, 21.0, OPENING, CLOSING)

    assert coordinator._delivered_training_power(room, "heating", 0.03, None) == pytest.approx(0.15)
