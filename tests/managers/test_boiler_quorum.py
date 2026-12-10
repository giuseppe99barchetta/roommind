"""Boiler start quorum, run/off guards, fault recovery and bypass ownership."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState, bypass_entities

MONO = "custom_components.roommind.managers.boiler_manager.monotonic"


def _settings(**overrides):
    settings = {
        "climate_control_active": True,
        "boiler_entity": "climate.boiler",
        "hydraulic_bypass_entities": ["climate.bypass"],
        "hydraulic_bypass_open_temperature": 28,
        "boiler_startup_delay_seconds": 30,
        "boiler_shutdown_delay_seconds": 60,
        "boiler_min_run_minutes": 5,
        "boiler_min_off_minutes": 0,  # immediate start; the minimum off time has its own tests
        "boiler_fault_retry_minutes": 5,
        "hydraulic_bypass_child_lock": False,
        "boiler_min_open_valves": 1,  # open valves: test_boiler_open_valves.py
    }
    settings.update(overrides)
    return settings


def _hass(bypass_state="heat", bypass_temp=28):
    states = {
        "climate.bypass": SimpleNamespace(state=bypass_state, attributes={"temperature": bypass_temp}),
        "climate.boiler": SimpleNamespace(state="off", attributes={}),
    }
    hass = MagicMock()
    hass.states.get.side_effect = states.get

    async def call(_domain, _service, data, **_):
        if data.get("entity_id") == "climate.boiler":
            states["climate.boiler"] = SimpleNamespace(state=data["hvac_mode"], attributes={})

    hass.services.async_call = AsyncMock(side_effect=call)
    return hass, states


def _boiler_calls(hass, mode):
    return [
        c
        for c in hass.services.async_call.call_args_list
        if c.args[2] == {"entity_id": "climate.boiler", "hvac_mode": mode}
    ]


async def _tick(mgr, settings, demand, t):
    with patch(MONO, return_value=t):
        await mgr.async_reconcile(settings, set(demand))


@pytest.mark.asyncio
async def test_single_room_below_quorum_never_starts_boiler_and_closes_bypass():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2)

    await _tick(mgr, settings, {"bagno"}, 100.0)
    await _tick(mgr, settings, {"bagno"}, 200.0)

    assert mgr.state == BoilerState.OFF
    assert not mgr.heat_available
    assert not _boiler_calls(hass, "heat")
    # The bypass is idled once (it may have been left open), not every tick.
    releases = [
        c
        for c in hass.services.async_call.call_args_list
        if c.args[2] == {"entity_id": "climate.bypass", "hvac_mode": "off"}
    ]
    assert len(releases) == 1


@pytest.mark.asyncio
async def test_quorum_starts_boiler_and_any_demand_keeps_it_running():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2)

    await _tick(mgr, settings, {"bagno", "studio"}, 100.0)
    assert mgr.state == BoilerState.PREOPENING
    assert mgr.heat_available
    await _tick(mgr, settings, {"bagno", "studio"}, 131.0)
    assert mgr.state == BoilerState.ON

    # One room satisfied: below the start quorum, but the boiler keeps running.
    await _tick(mgr, settings, {"bagno"}, 1000.0)
    assert mgr.state == BoilerState.ON


@pytest.mark.asyncio
async def test_quorum_lost_during_preopening_aborts_without_firing():
    hass, _ = _hass(bypass_state="off", bypass_temp=7)
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2)

    await _tick(mgr, settings, {"bagno", "studio"}, 100.0)
    await _tick(mgr, settings, {"bagno"}, 120.0)

    assert mgr.state == BoilerState.OFF
    assert not _boiler_calls(hass, "heat")


@pytest.mark.asyncio
async def test_minimum_run_time_holds_boiler_on_after_demand_drops():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings()

    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 131.0)
    assert mgr.state == BoilerState.ON

    await _tick(mgr, settings, set(), 200.0)  # 69 s after start
    assert mgr.state == BoilerState.ON
    assert not _boiler_calls(hass, "off")

    await _tick(mgr, settings, set(), 131.0 + 300.0)
    assert mgr.state == BoilerState.POSTSTOP
    assert _boiler_calls(hass, "off")


@pytest.mark.asyncio
async def test_minimum_off_time_delays_restart():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_run_minutes=0, boiler_min_off_minutes=3)

    await _tick(mgr, settings, set(), -100.0)  # seen off long enough before the first start
    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 131.0)
    await _tick(mgr, settings, set(), 140.0)
    assert mgr.state == BoilerState.POSTSTOP

    await _tick(mgr, settings, {"studio"}, 150.0)  # 10 s after stopping
    assert mgr.state == BoilerState.POSTSTOP
    await _tick(mgr, settings, {"studio"}, 140.0 + 181.0)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_lost_bypass_faults_once_then_retries_and_recovers():
    hass, states = _hass()
    mgr = BoilerManager(hass)
    settings = _settings()

    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 131.0)
    assert mgr.state == BoilerState.ON

    # Someone presses the valve: it drops to its own schedule mode.
    states["climate.bypass"] = SimpleNamespace(state="auto", attributes={"temperature": 28})
    await _tick(mgr, settings, {"studio"}, 200.0)
    assert mgr.state == BoilerState.FAULT
    assert mgr.fault_reason
    assert len(_boiler_calls(hass, "off")) == 1

    # No OFF spam while faulted.
    await _tick(mgr, settings, {"studio"}, 260.0)
    assert len(_boiler_calls(hass, "off")) == 1

    # After the retry window the start sequence runs again and recovers.
    states["climate.bypass"] = SimpleNamespace(state="heat", attributes={"temperature": 28})
    await _tick(mgr, settings, {"studio"}, 200.0 + 300.0)
    assert mgr.state == BoilerState.OFF
    await _tick(mgr, settings, {"studio"}, 530.0)
    assert mgr.state == BoilerState.PREOPENING
    await _tick(mgr, settings, {"studio"}, 561.0)
    assert mgr.state == BoilerState.ON
    assert mgr.fault_reason is None


@pytest.mark.asyncio
async def test_fault_clears_when_demand_ends():
    hass, _ = _hass(bypass_state="off", bypass_temp=7)
    mgr = BoilerManager(hass)
    settings = _settings()

    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 191.0)
    assert mgr.state == BoilerState.FAULT

    await _tick(mgr, settings, set(), 200.0)
    assert mgr.state == BoilerState.OFF
    assert mgr.fault_reason is None


def test_bypass_entities_only_when_a_boiler_is_configured():
    assert bypass_entities({"hydraulic_bypass_entities": ["climate.bypass"]}) == set()
    assert bypass_entities(_settings()) == {"climate.bypass"}


@pytest.mark.asyncio
async def test_child_lock_is_enabled_on_bypass_when_requested():
    hass, states = _hass()
    states["switch.bypass_child_lock"] = SimpleNamespace(state="off", attributes={})
    mgr = BoilerManager(hass)
    mgr._child_lock_switches = MagicMock(return_value=["switch.bypass_child_lock"])

    await _tick(mgr, _settings(hydraulic_bypass_child_lock=True), {"studio"}, 100.0)

    assert any(
        c.args[:3] == ("switch", "turn_on", {"entity_id": "switch.bypass_child_lock"})
        for c in hass.services.async_call.call_args_list
    )


@pytest.mark.asyncio
async def test_child_lock_untouched_when_disabled():
    hass, states = _hass()
    states["switch.bypass_child_lock"] = SimpleNamespace(state="off", attributes={})
    mgr = BoilerManager(hass)
    mgr._child_lock_switches = MagicMock(return_value=["switch.bypass_child_lock"])

    await _tick(mgr, _settings(hydraulic_bypass_child_lock=False), {"studio"}, 100.0)

    assert not any(c.args[0] == "switch" for c in hass.services.async_call.call_args_list)


def _lock_calls(hass, service):
    return [c for c in hass.services.async_call.call_args_list if c.args[:2] == ("switch", service)]


@pytest.mark.asyncio
async def test_child_lock_is_released_when_a_valve_stops_being_the_bypass():
    hass, states = _hass()
    states["switch.bypass_child_lock"] = SimpleNamespace(state="on", attributes={})
    mgr = BoilerManager(hass)
    mgr._child_lock_switches = MagicMock(return_value=["switch.bypass_child_lock"])

    await _tick(mgr, _settings(hydraulic_bypass_child_lock=True), set(), 100.0)
    assert _lock_calls(hass, "turn_off") == []  # still the bypass: its lock stays

    moved = _settings(hydraulic_bypass_child_lock=True, hydraulic_bypass_entities=["climate.kitchen"])
    await _tick(mgr, moved, set(), 130.0)
    assert [c.args[2] for c in _lock_calls(hass, "turn_off")] == [{"entity_id": "switch.bypass_child_lock"}]

    states["switch.bypass_child_lock"] = SimpleNamespace(state="off", attributes={})
    await _tick(mgr, moved, set(), 160.0)
    assert len(_lock_calls(hass, "turn_off")) == 1  # released once, not every cycle


@pytest.mark.asyncio
async def test_failed_child_lock_release_is_retried():
    hass, states = _hass()
    states["switch.bypass_child_lock"] = SimpleNamespace(state="on", attributes={})
    mgr = BoilerManager(hass)
    mgr._child_lock_switches = MagicMock(return_value=["switch.bypass_child_lock"])
    await _tick(mgr, _settings(hydraulic_bypass_child_lock=True), set(), 100.0)

    moved = _settings(hydraulic_bypass_child_lock=True, hydraulic_bypass_entities=["climate.kitchen"])
    hass.services.async_call.side_effect = RuntimeError("zigbee timeout")
    await _tick(mgr, moved, set(), 130.0)
    hass.services.async_call.side_effect = None
    await _tick(mgr, moved, set(), 160.0)

    assert len(_lock_calls(hass, "turn_off")) == 2


@pytest.mark.asyncio
async def test_failed_shutdown_in_fault_is_retried_until_it_succeeds():
    """Codex P1: a failed OFF while faulted must not be silently dropped."""
    hass, states = _hass()
    mgr = BoilerManager(hass)
    settings = _settings()
    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 131.0)
    assert mgr.state == BoilerState.ON

    states["climate.bypass"] = SimpleNamespace(state="auto", attributes={"temperature": 28})
    mgr._set_boiler = AsyncMock(return_value=False)  # boiler unreachable
    await _tick(mgr, settings, {"studio"}, 200.0)
    assert mgr.state == BoilerState.FAULT

    # Demand disappears: still faulted, bypass not released, OFF retried.
    await _tick(mgr, settings, set(), 230.0)
    await _tick(mgr, settings, set(), 260.0)
    assert mgr.state == BoilerState.FAULT
    assert mgr._set_boiler.await_count == 3
    assert not any(
        c.args[2] == {"entity_id": "climate.bypass", "hvac_mode": "off"}
        for c in hass.services.async_call.call_args_list
    )

    mgr._set_boiler = AsyncMock(return_value=True)
    await _tick(mgr, settings, set(), 290.0)
    assert mgr.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_failed_normal_stop_keeps_boiler_on_and_bypass_open():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_run_minutes=0)
    await _tick(mgr, settings, {"studio"}, 100.0)
    await _tick(mgr, settings, {"studio"}, 131.0)

    mgr._set_boiler = AsyncMock(return_value=False)
    await _tick(mgr, settings, set(), 200.0)
    assert mgr.state == BoilerState.ON
    mgr._set_boiler = AsyncMock(return_value=True)
    await _tick(mgr, settings, set(), 230.0)
    assert mgr.state == BoilerState.POSTSTOP


@pytest.mark.asyncio
async def test_room_waiting_too_long_starts_boiler_alone():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2, boiler_max_wait_minutes=60)

    await _tick(mgr, settings, {"bagno"}, 100.0)
    await _tick(mgr, settings, {"bagno"}, 100.0 + 59 * 60)
    assert mgr.state == BoilerState.OFF

    await _tick(mgr, settings, {"bagno"}, 100.0 + 60 * 60)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_max_wait_zero_keeps_quorum_strict():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2, boiler_max_wait_minutes=0)

    await _tick(mgr, settings, {"bagno"}, 100.0)
    await _tick(mgr, settings, {"bagno"}, 100.0 + 24 * 3600)
    assert mgr.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_quorum_counts_radiator_valves_by_default():
    """A room with two radiators meets a quorum of two on its own."""
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2)

    await _tick(mgr, settings | {}, {"sala"}, 100.0)
    assert mgr.state == BoilerState.OFF  # no valve counts given: falls back to rooms

    with patch(MONO, return_value=200.0):
        await mgr.async_reconcile(settings, {"sala"}, {"sala": 2})
    assert mgr.demand_count == 2
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_single_valve_room_still_below_quorum():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    with patch(MONO, return_value=100.0):
        await mgr.async_reconcile(_settings(boiler_min_demand_rooms=2), {"bagno"}, {"bagno": 1})
    assert mgr.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_rooms_unit_ignores_valve_counts():
    hass, _ = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_demand_rooms=2, boiler_demand_unit="rooms")
    with patch(MONO, return_value=100.0):
        await mgr.async_reconcile(settings, {"sala"}, {"sala": 2})
    assert mgr.demand_count == 1
    assert mgr.state == BoilerState.OFF
