"""A room's lasting heat source strategy routes the standard plan, and nothing else."""

from __future__ import annotations

import pytest

from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan
from custom_components.roommind.utils.heat_source_strategy import AUTO, TARGET_REACHED, policy, route

AC, TRV = "climate.ac", "climate.trv"
ROOM = {
    "temperature_sensor": "sensor.t",
    "heat_source_orchestration": True,
    "devices": [{"entity_id": AC, "type": "ac"}, {"entity_id": TRV, "type": "trv"}],
}


def _room(strategy, **fallbacks):
    return {**ROOM, "heat_source_strategy": strategy, **{f"heat_source_fallback_{k}": v for k, v in fallbacks.items()}}


def _plan(active, devices=("ac", "thermostat")):
    eids = {"ac": AC, "thermostat": TRV}
    commands = [
        DeviceCommand(eids[t], "x", t, active in ("both", {"ac": "secondary", "thermostat": "primary"}[t]), 1.0, "")
        for t in devices
    ]
    return HeatSourcePlan(commands, active, "evaluator")


def _on(plan):
    return {c.entity_id for c in plan.commands if c.active}


def _route(plan, pol, **kw):
    args = {"power_fraction": 0.8, "ac_allowed": True, "unusable": set(), "grace_over": False, **kw}
    return route(plan, pol, **args)


def test_policy_defaults_and_scope():
    assert policy(ROOM) is AUTO
    assert policy(_room("nonsense")) is AUTO
    assert policy({**_room("prefer_ac"), "native_heat_source": True}) is AUTO
    assert policy({**_room("prefer_ac"), "heat_source_orchestration": False}) is AUTO
    assert policy({**_room("prefer_ac"), "devices": ROOM["devices"][:1]}) is AUTO
    assert policy({**_room("prefer_ac"), "temperature_sensor": ""}) is AUTO
    pref = policy(_room("prefer_ac"))
    assert pref.preferred == "ac" and pref.fallbacks == {"unavailable", "outdoor"}
    assert policy(_room("ac_only", unavailable=True)).fallbacks == frozenset()
    assert policy(_room("prefer_radiators", power=True, outdoor=True)).fallbacks == {"unavailable"}


def test_auto_leaves_the_plan_alone():
    plan = _plan("primary")
    assert _route(plan, AUTO) is None
    assert _on(plan) == {TRV}


def test_prefer_ac_overrides_the_outdoor_preference():
    plan = _plan("primary")  # the evaluator chose the boiler for the cold
    assert _route(plan, policy(_room("prefer_ac"))) == "preferred_heat_pump"
    assert _on(plan) == {AC} and plan.active_sources == "secondary"


def test_large_deficit_keeps_both_only_when_allowed():
    plan = _plan("both")
    assert _route(plan, policy(_room("prefer_ac"))) == "preferred_heat_pump"
    assert _on(plan) == {AC}
    plan = _plan("both")
    assert _route(plan, policy(_room("prefer_ac", deficit=True))) == "fallback_deficit"
    assert _on(plan) == {AC, TRV} and plan.active_sources == "both"


def test_outdoor_limit_parks_the_ac():
    for fallback, reason, on in (
        (True, "fallback_outdoor_limit", {TRV}),
        (False, "fallback_disabled_by_policy", set()),
    ):
        plan = _plan("secondary")  # e.g. native keeps the AC command below its limit
        pol = policy(_room("prefer_ac", outdoor=fallback))
        assert _route(plan, pol, ac_allowed=False, grace_over=True) == reason
        assert _on(plan) == on
    assert plan.active_sources == "none"


def test_radiators_never_start_the_ac_below_its_limit():
    plan = _plan("secondary", ("ac", "thermostat"))
    plan.commands = [c for c in plan.commands if c.device_type == "ac"]  # radiators unavailable
    assert _route(plan, policy(_room("prefer_radiators")), ac_allowed=False, grace_over=True) == "no_usable_source"
    assert _on(plan) == set()


@pytest.mark.parametrize(
    ("grace_over", "fallback", "reason", "on"),
    [
        (False, True, "waiting_preferred_source", set()),
        (True, True, "fallback_device_unavailable", {TRV}),
        (True, False, "fallback_disabled_by_policy", set()),
    ],
)
def test_unavailable_ac_waits_then_falls_back(grace_over, fallback, reason, on):
    plan = _plan("primary", ("thermostat",))  # the evaluator dropped the unavailable AC
    assert _route(plan, policy(_room("prefer_ac", unavailable=fallback)), grace_over=grace_over) == reason
    assert _on(plan) == on
    assert plan.active_sources == ("primary" if on else "none")


def test_a_held_ac_is_not_usable():
    plan = _plan("secondary")
    assert _route(plan, policy(_room("prefer_ac")), unusable={AC}) == "waiting_preferred_source"
    assert _on(plan) == set()


def test_only_strategies_never_use_the_other_source():
    plan = _plan("primary", ("thermostat",))
    assert _route(plan, policy(_room("ac_only")), grace_over=True) == "fallback_disabled_by_policy"
    assert _on(plan) == set()
    plan = _plan("secondary", ("ac",))
    assert _route(plan, policy(_room("radiators_only")), grace_over=True) == "fallback_disabled_by_policy"
    assert _on(plan) == set()


def test_prefer_radiators():
    plan = _plan("secondary")
    assert _route(plan, policy(_room("prefer_radiators"))) == "preferred_radiators"
    assert _on(plan) == {TRV} and plan.active_sources == "primary"


def test_return_trip_keeps_the_radiators_for_the_boiler():
    plan = _plan("secondary")
    assert _route(plan, policy(_room("prefer_ac")), hold_radiators=True) == "fallback_hold_boiler_min_run"
    assert _on(plan) == {TRV}


def test_a_weak_ac_keeps_heating_while_the_boiler_holds():
    """prefer_ac + response: the radiators it called in start the boiler; the AC stays on beside them."""
    plan = _plan("secondary")
    pol = policy(_room("prefer_ac", response=True))
    assert _route(plan, pol, hold_radiators=True, insufficient=True) == "fallback_insufficient_response"
    assert _on(plan) == {AC, TRV}


def test_return_trip_needs_the_ac_back():
    plan = _plan("primary", ("thermostat",))  # AC still offline
    pol = policy(_room("prefer_ac"))
    assert _route(plan, pol, hold_radiators=True, grace_over=True) == "fallback_device_unavailable"


def test_deficit_keeps_the_evaluator_split():
    plan = _plan("both")
    plan.commands[0].power_fraction = 0.35  # the AC share of "both"
    _route(plan, policy(_room("prefer_ac", deficit=True)))
    assert [c.power_fraction for c in plan.commands] == [0.35, 1.0]


def test_target_reached_is_untouched():
    plan = _plan("none")
    plan.reason = TARGET_REACHED
    assert _route(plan, policy(_room("prefer_ac"))) is None


@pytest.mark.parametrize(
    ("grace_over", "fallback", "reason"),
    [
        (False, True, "waiting_preferred_source"),
        (True, True, "no_usable_source"),
        (True, False, "fallback_disabled_by_policy"),
    ],
)
def test_no_device_at_all_is_explained(grace_over, fallback, reason):
    plan = _plan("none", ())  # the routing found nothing usable, though the room needs heat
    plan.reason = "none"
    assert _route(plan, policy(_room("prefer_ac", unavailable=fallback)), grace_over=grace_over) == reason


@pytest.mark.parametrize("strategy", ["prefer_radiators", "prefer_ac"])
def test_an_insufficient_preferred_source_gets_help_only_when_allowed(strategy):
    """P1: the learned response says the preferred source cannot reach the target alone."""
    preferred, other = (TRV, AC) if strategy == "prefer_radiators" else (AC, TRV)
    plan = _plan("primary" if strategy == "prefer_radiators" else "secondary")
    assert _route(plan, policy(_room(strategy, response=True)), insufficient=True) == "fallback_insufficient_response"
    assert _on(plan) == {preferred, other}
    assert plan.active_sources == "both"
    assert all(c.power_fraction == 0.8 for c in plan.commands)
    plan = _plan("primary" if strategy == "prefer_radiators" else "secondary")
    assert _route(plan, policy(_room(strategy)), insufficient=True).startswith("preferred_")  # off by default
    assert _on(plan) == {preferred}
    plan = _plan("primary" if strategy == "prefer_radiators" else "secondary")
    assert _route(plan, policy(_room(strategy, response=True))).startswith("preferred_")  # not insufficient
    assert _on(plan) == {preferred}


def test_an_insufficient_source_needs_a_usable_other_one():
    plan = _plan("primary")
    pol = policy(_room("prefer_radiators", response=True))
    assert _route(plan, pol, insufficient=True, unusable={AC}) == "preferred_radiators"
    assert _on(plan) == {TRV}


def test_only_strategies_have_no_response_fallback():
    assert "response" not in policy(_room("radiators_only", response=True)).fallbacks
    assert "response" in policy(_room("prefer_radiators", response=True)).fallbacks
    assert "response" not in policy(_room("prefer_ac")).fallbacks  # off by default
