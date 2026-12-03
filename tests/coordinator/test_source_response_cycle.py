"""Per-source heating rates (P1) through full control cycles: the bedroom radiator behind the door."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.roommind.control.source_response import SourceEstimate

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import TRV
from .test_heat_source_strategy_cycle import _home

WEAK = SourceEstimate(rate=0.3, std=0.1, samples=100, status="ok")
STRONG = SourceEstimate(rate=4.0, std=0.2, samples=100, status="ok")


def _known(rates):
    return lambda area_id, source: rates.get(source)


def _weak_radiators(home, rates=None):
    rates = {"radiators": WEAK} if rates is None else rates
    return patch.object(home.coordinator._model_manager, "known_source_rate", side_effect=_known(rates))


def _response(home, on=True):
    home.room["heat_source_fallback_response"] = on


@pytest.mark.asyncio
async def test_weak_radiators_get_the_ac_when_the_fallback_allows(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    _response(home)
    with _weak_radiators(home):
        state = await home.cycle()
    assert state["heat_source_reason"] == "fallback_insufficient_response"
    assert state["active_heat_sources"] == "both"
    assert home.started(AC)
    assert home.boiler_demand == {AREA}  # the radiators still heat and ask the boiler
    assert state["heat_source_response"]["insufficient"] == "radiators"
    assert state["heat_source_response"]["radiators"] == "ok"
    assert state["heat_source_strategy"] == "prefer_radiators"  # the choice itself never changes
    assert home.room["heat_source_strategy"] == "prefer_radiators"


@pytest.mark.asyncio
async def test_weak_radiators_alone_while_the_fallback_is_off(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    with _weak_radiators(home):
        state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_radiators"
    assert not home.started(AC)
    assert state["heat_source_response"]["insufficient"] is None
    assert state["heat_source_response"]["evidence"] is None


@pytest.mark.asyncio
async def test_radiators_that_can_reach_the_target_are_enough(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    _response(home)
    with _weak_radiators(home, {"radiators": STRONG}):
        state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_radiators"
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_without_evidence_nothing_changes_and_the_room_says_why(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    _response(home)
    state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_radiators"
    assert not home.started(AC)
    assert state["heat_source_response"] == {
        "radiators": "no_data",
        "ac": "no_data",
        "insufficient": None,
        "evidence": "insufficient_learning_evidence",
    }


@pytest.mark.asyncio
async def test_an_insufficient_verdict_holds_a_while(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    _response(home)
    with patch("custom_components.roommind.coordinator.time.monotonic", return_value=1000.0):
        with _weak_radiators(home):
            await home.cycle()
        with _weak_radiators(home, {}):  # the evidence is gone for a moment
            state = await home.cycle()
    assert state["heat_source_reason"] == "fallback_insufficient_response"
    with patch("custom_components.roommind.coordinator.time.monotonic", return_value=1000.0 + 31 * 60):
        with _weak_radiators(home, {}):
            state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_radiators"


@pytest.mark.asyncio
async def test_rooms_without_both_sources_report_nothing(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    state = await home.cycle()
    assert state["heat_source_response"] is None
    assert AREA not in home.coordinator._model_manager._source_hints


@pytest.mark.asyncio
async def test_the_controller_is_told_which_sources_heat(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac")
    await home.cycle()
    await home.cycle()  # the hint follows the last plan
    assert home.coordinator._model_manager._source_hints[AREA] == "ac"


def _labels(home, *, trv_action, ac_action, plan_active):
    from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan

    home.states[TRV] = SimpleNamespace(state="heat", attributes={"hvac_action": trv_action})
    home.states[AC] = SimpleNamespace(state="heat", attributes={"hvac_action": ac_action})
    plan = HeatSourcePlan(
        [
            DeviceCommand(TRV, "primary", "thermostat", TRV in plan_active, 1.0, ""),
            DeviceCommand(AC, "secondary", "ac", AC in plan_active, 1.0, ""),
        ],
        "both",
        "",
    )
    return home.coordinator._source_training_fractions(home.room, "heating", 1.0, plan)


@pytest.mark.asyncio
async def test_each_source_is_labelled_by_what_it_delivers(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators")
    assert _labels(home, trv_action="heating", ac_action="idle", plan_active={TRV}) == (1.0, 0.0)
    assert _labels(home, trv_action="heating", ac_action="heating", plan_active={TRV, AC}) == (1.0, 1.0)
    # The bedroom TRV warm on its own sensor closes: no radiator heat, nothing wrongly learned
    assert _labels(home, trv_action="idle", ac_action="idle", plan_active={TRV}) == (0.0, 0.0)
    assert home.coordinator._source_training_fractions(home.room, "idle", 0.0, None) == (0.0, 0.0)


@pytest.mark.asyncio
async def test_paused_learning_learns_no_source(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0, learning_disabled_rooms=[AREA])
    with patch.object(home.coordinator._ekf_training, "process") as process:
        await home.cycle()
    process.assert_not_called()


@pytest.mark.asyncio
async def test_the_cycle_feeds_the_per_source_learner(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    with patch.object(home.coordinator._ekf_training, "process") as process:
        await home.cycle()
    assert process.call_args.kwargs["source_fractions"] is not None


@pytest.mark.asyncio
async def test_a_weak_ac_stays_on_while_the_boiler_it_called_in_runs(hass, mock_config_entry):
    """prefer_ac + response: the boiler's minimum run must not park the AC that still heats."""
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    _response(home)
    with _weak_radiators(home, {"ac": WEAK}):
        first = await home.cycle()
        assert first["heat_source_reason"] == "fallback_insufficient_response"
        home.states[AC].state = "heat"  # both started
        home.states[TRV].state = "heat"
        second = await home.cycle()
    assert second["heat_source_reason"] == "fallback_insufficient_response"
    assert second["active_heat_sources"] == "both"


@pytest.mark.asyncio
async def test_a_verdict_is_not_shown_once_the_fallback_is_off(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    _response(home)
    with _weak_radiators(home):
        await home.cycle()
        _response(home, on=False)
        state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_radiators"
    assert state["heat_source_response"]["insufficient"] is None


@pytest.mark.asyncio
async def test_the_bedroom_learned_end_to_end(hass, mock_config_entry):
    """No mocked rate: a room whose radiator barely moved the temperature learns it, and gets the AC.

    On a cold morning (5 °C) even its optimistic hold, 5 + (rate + 2 std) / U, stays well below 21 °C.
    """
    from tests.control.test_source_response import _trained_room

    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=5.0)
    _response(home)
    home.coordinator._model_manager._estimators[AREA] = _trained_room()
    radiators = home.coordinator._model_manager.known_source_rate(AREA, "radiators")
    assert radiators is not None and radiators.rate < 0.6  # learned, not patched
    state = await home.cycle()
    assert state["heat_source_reason"] == "fallback_insufficient_response"
    assert home.started(AC)
