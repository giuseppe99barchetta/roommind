"""A boiler thermostat that is commanded on but does not heat, and one that comes back after a restart."""

from types import SimpleNamespace

import pytest

from custom_components.roommind.managers.boiler_manager import (
    BOILER_IDLE_SECONDS,
    BoilerManager,
    BoilerState,
)

from .test_boiler_quorum import _boiler_calls, _hass, _settings, _tick

DEMAND = {"studio"}


def _boiler(states, state="heat", action="idle", target=25, current=16.4):
    states["climate.boiler"] = SimpleNamespace(
        state=state, attributes={"hvac_action": action, "temperature": target, "current_temperature": current}
    )


async def _running(**attributes):
    """A boiler that is on since t=31 and then reports the given attributes."""
    hass, states = _hass()
    mgr = BoilerManager(hass)
    settings = _settings(boiler_min_run_minutes=10, boiler_min_off_minutes=10)
    await _tick(mgr, settings, DEMAND, 0.0)
    await _tick(mgr, settings, DEMAND, 600.0)
    await _tick(mgr, settings, DEMAND, 631.0)
    assert mgr.state == BoilerState.ON
    _boiler(states, **attributes)
    return hass, states, mgr, settings


@pytest.mark.asyncio
async def test_a_stuck_thermostat_is_restarted_once_with_the_minimum_off_time_then_reported():
    hass, states, mgr, settings = await _running()
    await _tick(mgr, settings, DEMAND, 660.0)
    await _tick(mgr, settings, DEMAND, 660.0 + BOILER_IDLE_SECONDS - 1)
    assert mgr.state == BoilerState.ON
    assert not _boiler_calls(hass, "off")

    off_at = 660.0 + BOILER_IDLE_SECONDS
    await _tick(mgr, settings, DEMAND, off_at)
    assert mgr.state == BoilerState.POSTSTOP
    assert len(_boiler_calls(hass, "off")) == 1
    assert not mgr.stuck

    # off (post-circulation, then the minimum off time) and only then on again
    await _tick(mgr, settings, DEMAND, off_at + 60)
    await _tick(mgr, settings, DEMAND, off_at + 599)
    assert len(_boiler_calls(hass, "heat")) == 1
    await _tick(mgr, settings, DEMAND, off_at + 600)
    await _tick(mgr, settings, DEMAND, off_at + 631)
    assert mgr.state == BoilerState.ON
    assert len(_boiler_calls(hass, "heat")) == 2
    assert not mgr.manual_off

    # still idle: keep it on and the valves open, say so, no further cycles
    _boiler(states)
    for t in (700, 700 + BOILER_IDLE_SECONDS, 5000, 9000):
        await _tick(mgr, settings, DEMAND, off_at + t)
    assert mgr.state == BoilerState.ON
    assert mgr.stuck
    assert mgr.diagnostics()["stuck"] is True
    assert len(_boiler_calls(hass, "off")) == 1

    _boiler(states, action="heating")
    await _tick(mgr, settings, DEMAND, off_at + 9100)
    assert not mgr.stuck


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attributes",
    [
        {"action": "heating"},
        {"target": 20, "current": 19.5},  # at its setpoint
        {"action": None},  # no feedback
        {"current": None},
    ],
)
async def test_an_idle_that_is_no_fault_is_left_alone(attributes):
    hass, _, mgr, settings = await _running(**attributes)
    for t in (660, 2000, 4000):
        await _tick(mgr, settings, DEMAND, t)
    assert mgr.state == BoilerState.ON
    assert not mgr.stuck
    assert not _boiler_calls(hass, "off")


@pytest.mark.asyncio
async def test_modulation_restarts_the_idle_time():
    hass, states, mgr, settings = await _running()
    await _tick(mgr, settings, DEMAND, 660.0)
    _boiler(states, action="heating")
    await _tick(mgr, settings, DEMAND, 800.0)
    _boiler(states)
    await _tick(mgr, settings, DEMAND, 830.0)
    await _tick(mgr, settings, DEMAND, 829.0 + BOILER_IDLE_SECONDS)
    assert not _boiler_calls(hass, "off")


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", ["unavailable", "unknown"])
async def test_off_after_an_unreadable_thermostat_is_a_restart_not_a_manual_off(gap):
    hass, states, mgr, settings = await _running(action="heating")
    await _tick(mgr, settings, DEMAND, 660.0)
    states["climate.boiler"] = SimpleNamespace(state=gap, attributes={})
    await _tick(mgr, settings, DEMAND, 690.0)
    _boiler(states, state="off")
    await _tick(mgr, settings, DEMAND, 720.0)
    assert mgr.state == BoilerState.POSTSTOP
    assert not mgr.manual_off

    await _tick(mgr, settings, DEMAND, 720.0 + 599)
    assert len(_boiler_calls(hass, "heat")) == 1  # minimum off time
    await _tick(mgr, settings, DEMAND, 720.0 + 600)
    await _tick(mgr, settings, DEMAND, 720.0 + 631)
    assert mgr.state == BoilerState.ON


@pytest.mark.asyncio
async def test_an_off_after_the_thermostat_reported_on_again_is_still_manual():
    _, states, mgr, settings = await _running(action="heating")
    states["climate.boiler"] = SimpleNamespace(state="unavailable", attributes={})
    await _tick(mgr, settings, DEMAND, 660.0)
    _boiler(states, action="heating")
    await _tick(mgr, settings, DEMAND, 690.0)
    _boiler(states, state="off")
    await _tick(mgr, settings, DEMAND, 720.0)
    assert mgr.manual_off
