"""The boiler's minimum off time after a restart, when its real stop time is unknown (audit item 5)."""

from types import SimpleNamespace

import pytest

from custom_components.roommind.managers.boiler_manager import BoilerManager, BoilerState

from .test_boiler_quorum import _boiler_calls, _hass, _settings, _tick

MIN_OFF = 10  # minutes


def _restart(min_off=MIN_OFF):
    hass, states = _hass()
    return hass, states, BoilerManager(hass), _settings(boiler_min_off_minutes=min_off, boiler_min_run_minutes=0)


def _opened_bypass(hass) -> bool:
    return any(
        c.args[2].get("entity_id") == "climate.bypass"
        and (c.args[2].get("hvac_mode") == "heat" or "temperature" in c.args[2])
        for c in hass.services.async_call.call_args_list
    )


@pytest.mark.asyncio
async def test_after_a_restart_the_first_start_waits_the_minimum_off_time():
    hass, _, mgr, settings = _restart()

    await _tick(mgr, settings, {"studio"}, 0.0)
    await _tick(mgr, settings, {"studio"}, 31.0)  # the old code fired here, after the start delay
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60 - 1)
    assert mgr.state == BoilerState.OFF
    assert not mgr.heat_available
    assert not _boiler_calls(hass, "heat")

    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60 + 31)
    assert mgr.state == BoilerState.ON


@pytest.mark.asyncio
async def test_unavailable_never_counts_as_off():
    hass, states, mgr, settings = _restart()
    states["climate.boiler"] = SimpleNamespace(state="unavailable", attributes={})
    await _tick(mgr, settings, {"studio"}, 0.0)
    await _tick(mgr, settings, {"studio"}, 60.0)
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={})
    await _tick(mgr, settings, {"studio"}, 120.0)  # the count starts here

    await _tick(mgr, settings, {"studio"}, 120.0 + MIN_OFF * 60 - 1)
    assert mgr.state == BoilerState.OFF
    await _tick(mgr, settings, {"studio"}, 120.0 + MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING
    assert not _boiler_calls(hass, "heat")


@pytest.mark.asyncio
async def test_a_gap_before_the_start_restarts_the_count():
    _, states, mgr, settings = _restart()
    await _tick(mgr, settings, {"studio"}, 0.0)
    states["climate.boiler"] = SimpleNamespace(state="unavailable", attributes={})
    await _tick(mgr, settings, {"studio"}, 300.0)  # it may have run meanwhile
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={})
    await _tick(mgr, settings, {"studio"}, 600.0)

    await _tick(mgr, settings, {"studio"}, 600.0 + MIN_OFF * 60 - 1)
    assert mgr.state == BoilerState.OFF
    await _tick(mgr, settings, {"studio"}, 600.0 + MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_a_gap_during_preopening_goes_back_to_off_and_waits_again():
    hass, states, mgr, settings = _restart()
    await _tick(mgr, settings, {"studio"}, 0.0)
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING

    states["climate.boiler"] = SimpleNamespace(state="unavailable", attributes={})
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60 + 10)
    assert mgr.state == BoilerState.OFF
    assert not mgr.heat_available  # the AC fallback may heat meanwhile

    states["climate.boiler"] = SimpleNamespace(state="off", attributes={})
    restart = MIN_OFF * 60 + 40
    await _tick(mgr, settings, {"studio"}, restart)
    await _tick(mgr, settings, {"studio"}, restart + MIN_OFF * 60 - 1)
    assert mgr.state == BoilerState.OFF
    assert not _boiler_calls(hass, "heat")

    await _tick(mgr, settings, {"studio"}, restart + MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING
    await _tick(mgr, settings, {"studio"}, restart + MIN_OFF * 60 + 31)
    assert mgr.state == BoilerState.ON


@pytest.mark.asyncio
async def test_no_minimum_off_time_starts_at_once():
    _, _, mgr, settings = _restart(min_off=0)
    await _tick(mgr, settings, {"studio"}, 0.0)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_cold_restart_without_demand_does_not_open_the_bypass():
    hass, _, mgr, settings = _restart()
    for t in (0.0, 30.0, 90.0, 400.0):
        await _tick(mgr, settings, set(), t)
    assert mgr.state == BoilerState.OFF
    assert not _opened_bypass(hass)  # no post-circulation without a real stop


@pytest.mark.asyncio
async def test_repeated_off_reports_do_not_move_the_count():
    _, _, mgr, settings = _restart()
    for t in range(0, MIN_OFF * 60, 30):
        await _tick(mgr, settings, set(), float(t))
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_off_on_off_between_two_cycles_restarts_the_count():
    """The boiler ran and stopped between two reconciliations: a new off report (audit inspection)."""
    hass, states, mgr, settings = _restart()
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t0")
    await _tick(mgr, settings, {"studio"}, 0.0)
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t1")  # off again, later
    await _tick(mgr, settings, {"studio"}, 300.0)

    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)
    assert mgr.state == BoilerState.OFF  # 10 minutes from the first report, but only 5 from the last stop
    await _tick(mgr, settings, {"studio"}, 300.0 + MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING
    assert not _boiler_calls(hass, "heat")


@pytest.mark.asyncio
async def test_a_new_off_report_during_preopening_stops_the_start():
    hass, states, mgr, settings = _restart()
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t0")
    await _tick(mgr, settings, {"studio"}, 0.0)
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t1")
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60 + 31)
    assert mgr.state == BoilerState.OFF
    assert not _boiler_calls(hass, "heat")


@pytest.mark.asyncio
async def test_another_boiler_entity_does_not_inherit_the_off_time():
    hass, states, mgr, settings = _restart()
    await _tick(mgr, settings, set(), 0.0)  # boiler A seen off for 10 minutes
    await _tick(mgr, settings, set(), MIN_OFF * 60)

    states["climate.boiler_b"] = SimpleNamespace(state="off", attributes={})
    other = {**settings, "boiler_entity": "climate.boiler_b"}
    await _tick(mgr, other, {"studio"}, MIN_OFF * 60 + 1)
    assert mgr.state == BoilerState.OFF
    await _tick(mgr, other, {"studio"}, MIN_OFF * 60 + 1 + MIN_OFF * 60)
    assert mgr.state == BoilerState.PREOPENING


@pytest.mark.asyncio
async def test_clearing_the_boiler_forgets_its_off_time():
    _, _, mgr, settings = _restart()
    await _tick(mgr, settings, set(), 0.0)
    await _tick(mgr, {**settings, "boiler_entity": ""}, set(), 100.0)
    await _tick(mgr, settings, {"studio"}, MIN_OFF * 60)  # reconfigured: counting starts again here
    assert mgr.state == BoilerState.OFF


@pytest.mark.asyncio
async def test_a_stop_during_the_valve_work_counts_from_when_it_was_seen():
    """The final check uses the clock after the awaited valve calls, not the cycle's start time."""
    from unittest.mock import patch

    hass, states, mgr, settings = _restart()
    states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t0")
    clock = [0.0]
    with patch("custom_components.roommind.managers.boiler_manager.monotonic", side_effect=lambda: clock[0]):
        await mgr.async_reconcile(settings, {"studio"})
        clock[0] = MIN_OFF * 60
        await mgr.async_reconcile(settings, {"studio"})
        assert mgr.state == BoilerState.PREOPENING

        original = mgr._open_path

        async def slow_valves(s):
            clock[0] += 120.0  # the valve work takes two minutes; the boiler ran and stopped meanwhile
            states["climate.boiler"] = SimpleNamespace(state="off", attributes={}, last_changed="t1")
            return await original(s)

        mgr._open_path = slow_valves
        clock[0] = MIN_OFF * 60 + 31
        await mgr.async_reconcile(settings, {"studio"})
        assert not _boiler_calls(hass, "heat")
        seen_off = MIN_OFF * 60 + 31 + 120.0  # when the new stop was actually seen

        mgr._open_path = original
        clock[0] = seen_off + MIN_OFF * 60 - 1
        await mgr.async_reconcile(settings, {"studio"})
        assert mgr.state == BoilerState.OFF
        clock[0] = seen_off + MIN_OFF * 60
        await mgr.async_reconcile(settings, {"studio"})
        assert mgr.state == BoilerState.PREOPENING
