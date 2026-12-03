"""A room's lasting heat source strategy through full control cycles.

The bedroom case: the radiator sits behind the door and barely warms the room, so the AC is
preferred even on a cold morning, and the radiator is only an emergency source.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import TRV, Cycle
from .test_power_wait_radiators import BUDGET, T0

MONO = "custom_components.roommind.coordinator.time.monotonic"
NOW = "custom_components.roommind.coordinator.time.time"


def _home(hass, entry, strategy=None, *, room=19.5, outdoor=0.3, **settings):
    home = Cycle(hass, entry, **settings)
    if strategy is not None:
        home.room["heat_source_strategy"] = strategy
    home.weather(room=room, outdoor=outdoor)
    return home


def _closed(home, eid=TRV):
    return ("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"}) in home.calls


async def _at(home, seconds):
    with patch(MONO, return_value=10_000.0 + seconds), patch(NOW, return_value=T0 + seconds):
        return await home.cycle()


@pytest.mark.asyncio
async def test_without_a_strategy_the_cold_morning_goes_to_the_boiler(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    state = await home.cycle()
    assert state["active_heat_sources"] == "primary"
    assert home.boiler_demand == {AREA}
    assert state["heat_source_strategy"] == "auto"


@pytest.mark.asyncio
async def test_bedroom_prefers_the_ac_on_a_cold_morning(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac")
    state = await home.cycle()
    assert state["active_heat_sources"] == "secondary"
    assert state["heat_source_reason"] == "preferred_heat_pump"
    assert state["heat_source_strategy"] == "prefer_ac"
    assert home.started(AC)
    assert not home.started(TRV)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_a_setback_radiator_is_closed_also_at_the_target(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only")
    home.room["devices"][-1]["idle_action"] = "setback"
    home.states[TRV].state = "heat"
    await home.cycle()
    assert _closed(home)
    home.states[TRV].state = "heat"
    home.weather(room=23.0, outdoor=0.3)  # target reached: the controller idles the room
    state = await home.cycle()
    assert state["commanded_mode"] == "idle"
    assert _closed(home)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_a_closed_radiator_keeps_its_protection_cycle_due(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only")
    with patch.object(home.coordinator._valve_manager, "record_heating") as record:
        await home.cycle()
    assert all(TRV not in call.args[0] for call in record.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fallback", "source", "reason"),
    [(True, "primary", "fallback_outdoor_limit"), (False, "none", "fallback_disabled_by_policy")],
)
async def test_below_the_ac_limit(hass, mock_config_entry, fallback, source, reason):
    home = _home(hass, mock_config_entry, "prefer_ac")
    home.room["heat_source_ac_min_outdoor"] = -10.0
    home.room["heat_source_fallback_outdoor"] = fallback
    await _at(home, 0)
    assert home.started(AC)
    home.weather(room=19.5, outdoor=-12.0)
    state = await _at(home, 3600)  # well past any minimum run
    assert state["active_heat_sources"] == source
    assert state["heat_source_reason"] == reason
    assert ("climate", "set_hvac_mode", {"entity_id": AC, "hvac_mode": "off"}) in home.calls
    assert home.boiler_demand == ({AREA} if fallback else set())
    state = await _at(home, 3600 + 601)  # the cold is no outage: no unavailable fallback later
    assert state["heat_source_reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [True, False])
async def test_an_offline_ac_waits_then_falls_back(hass, mock_config_entry, fallback):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    home.room["heat_source_fallback_unavailable"] = fallback

    async def offline(seconds):
        home.states[AC].state = "unavailable"  # the fake obeys commands, so set it each time
        return await _at(home, seconds)

    state = await offline(0)
    assert state["active_heat_sources"] == "none"
    assert state["heat_source_reason"] == ("waiting_preferred_source" if fallback else "fallback_disabled_by_policy")
    assert state["commanded_mode"] == "idle"  # waiting is no heating: no boiler, no heating action
    assert not home.boiler_demand
    state = await offline(599)
    assert not home.boiler_demand
    state = await offline(601)
    if fallback:
        assert state["heat_source_reason"] == "fallback_device_unavailable"
        assert home.boiler_demand == {AREA}
    else:
        assert state["active_heat_sources"] == "none"
        assert not home.boiler_demand
    home.states[AC].state = "off"  # back
    if fallback:
        # The boiler run the fallback started is still young: the radiators stay for it
        state = await _at(home, 700)
        assert state["heat_source_reason"] == "fallback_hold_boiler_min_run"
        assert not home.started(AC)
    with patch.object(home.coordinator._boiler_manager, "radiators_must_stay", return_value=False):
        state = await _at(home, 800)
    assert state["heat_source_reason"] == "preferred_heat_pump"
    assert home.started(AC)


@pytest.mark.asyncio
async def test_a_blip_does_not_start_the_boiler(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    home.states[AC].state = "unavailable"
    await _at(home, 0)
    home.states[AC].state = "off"
    await _at(home, 300)
    home.states[AC].state = "unavailable"
    state = await _at(
        home, 700
    )  # 700 s since the first loss, but the AC was back in between  # a new outage starts a new grace
    assert state["heat_source_reason"] == "waiting_preferred_source"
    assert not home.boiler_demand


@pytest.mark.asyncio
@pytest.mark.parametrize(("fallback", "radiators"), [(False, False), (True, True)])
async def test_waiting_for_power(hass, mock_config_entry, fallback, radiators):
    home = _home(hass, mock_config_entry, "prefer_ac", **BUDGET, power_wait_radiator_minutes=30)
    home.room["heat_pump_power_watts"] = 800
    home.room["heat_source_fallback_power"] = fallback
    home.power(0)
    await _at(home, 0)
    state = await _at(home, 31 * 60)
    assert not home.started(AC)
    assert (home.boiler_demand == {AREA}) is radiators
    assert state["heat_source_reason"] == ("power_wait" if radiators else "preferred_heat_pump")


@pytest.mark.asyncio
@pytest.mark.parametrize(("fallback", "source"), [(False, "secondary"), (True, "both")])
async def test_large_deficit(hass, mock_config_entry, fallback, source):
    home = _home(hass, mock_config_entry, "prefer_ac", room=15.0, outdoor=10.0)
    home.room["heat_source_fallback_deficit"] = fallback
    state = await home.cycle()
    assert state["active_heat_sources"] == source
    assert home.started(AC)
    assert (home.boiler_demand == {AREA}) is fallback


@pytest.mark.asyncio
async def test_ac_only_with_every_ac_suspended_heats_with_nothing(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only", room=15.0, outdoor=-5.0)
    await home.cycle()
    home.states[TRV].state = "heat"
    await home.suspend(allow_fallback=True)
    state = await home.cycle()
    assert not home.boiler_demand
    assert not home.started(TRV)
    assert _closed(home)
    assert state["heat_source_reason"] == "fallback_disabled_by_policy"


@pytest.mark.asyncio
async def test_prefer_ac_lets_a_suspension_fall_back(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", room=15.0, outdoor=-5.0)
    await home.cycle()
    await home.suspend(allow_fallback=True)
    await home.cycle()
    assert home.boiler_demand == {AREA}


@pytest.mark.asyncio
async def test_prefer_radiators_on_a_mild_day(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", outdoor=10.0)
    state = await home.cycle()
    assert state["active_heat_sources"] == "primary"
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)


@pytest.mark.asyncio
async def test_radiators_wait_for_the_boiler_without_the_ac(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", boiler_min_demand_rooms=20, boiler_max_wait_minutes=0)
    state = await home.cycle()
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)
    assert state["boiler_wait"] is True


@pytest.mark.asyncio
async def test_radiators_only_never_starts_the_ac(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "radiators_only", room=15.0, outdoor=10.0)
    for seconds in (0, 700):
        home.states[TRV].state = "unavailable"  # the fake obeys commands, so set it each time
        state = await _at(home, seconds)
        assert not home.started(AC)
        assert not home.boiler_demand
    assert state["active_heat_sources"] == "none"


@pytest.mark.asyncio
async def test_a_manual_choice_comes_first(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac")
    home.room["heat_source_choice"] = {"mode": "radiators", "until": T0 + 60}
    with patch(NOW, return_value=T0):
        state = await home.cycle()
    assert state["heat_source_reason"] == "manual_choice"
    assert state["heat_source_strategy"] == "auto"
    assert state["heat_source_strategy_configured"] == "prefer_ac"
    assert home.boiler_demand == {AREA}
    with patch(NOW, return_value=T0 + 61):
        state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_heat_pump"
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_native_routing_ignores_the_strategy(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only", native=True)
    state = await home.cycle()
    assert state["heat_source_strategy"] == "auto"
    assert state["heat_source_reason"] != "preferred_heat_pump"


@pytest.mark.asyncio
async def test_cooling_is_untouched(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_radiators", room=27.0, outdoor=30.0)
    home.room["room_hvac_mode"] = "cool"
    home.room["logical_cool_target"] = 24.0
    await home.cycle()
    assert home.started(AC)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_both_sources_offline_keep_the_outage_clock(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)

    async def run(seconds, trv):
        home.states[AC].state = "unavailable"
        home.states[TRV].state = trv
        return await _at(home, seconds)

    await run(0, "unavailable")
    await run(900, "unavailable")
    state = await run(901, "off")  # only the radiator came back: the AC is past its grace already
    assert state["heat_source_reason"] == "fallback_device_unavailable"
    assert home.boiler_demand == {AREA}


@pytest.mark.asyncio
async def test_a_released_suspension_waits_for_the_boiler_run(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", room=15.0, outdoor=-5.0)
    await home.cycle()
    await home.suspend(allow_fallback=True)
    await home.cycle()
    assert home.boiler_demand == {AREA}
    await home.resume()
    with patch.object(home.coordinator._boiler_manager, "radiators_must_stay", return_value=True):
        state = await home.cycle()
    assert state["heat_source_reason"] == "fallback_hold_boiler_min_run"
    assert home.boiler_demand == {AREA}
    with patch.object(home.coordinator._boiler_manager, "radiators_must_stay", return_value=False):
        state = await home.cycle()
    assert state["heat_source_reason"] == "preferred_heat_pump"


@pytest.mark.asyncio
async def test_live_state_while_cooling(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only", room=27.0, outdoor=30.0)
    home.room["room_hvac_mode"] = "cool"
    state = await home.cycle()
    assert (state["heat_source_strategy"], state["heat_source_strategy_configured"]) == ("ac_only", "ac_only")


@pytest.mark.asyncio
async def test_too_cold_stops_a_setback_ac_although_the_room_goes_idle(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=5.0)
    home.room["heat_source_ac_min_outdoor"] = -10.0
    home.room["heat_source_fallback_outdoor"] = False
    home.room["devices"][0]["idle_action"] = "setback"
    await _at(home, 0)
    assert home.started(AC)
    home.weather(room=19.5, outdoor=-12.0)
    state = await _at(home, 3600)  # past the compressor minimum run
    assert state["commanded_mode"] == "idle"
    assert ("climate", "set_hvac_mode", {"entity_id": AC, "hvac_mode": "off"}) in home.calls
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_a_recovery_while_idle_ends_the_outage(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    home.states[AC].state = "unavailable"
    await _at(home, 0)  # outage starts while heating
    home.weather(room=23.0, outdoor=10.0)  # target reached: idle cycles
    home.states[AC].state = "off"
    await _at(home, 300)  # the AC is back during idle
    home.weather(room=19.5, outdoor=10.0)
    home.states[AC].state = "unavailable"
    state = await _at(home, 900)  # a fresh failure gets its own grace
    assert state["heat_source_reason"] == "waiting_preferred_source"
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_a_suspension_fallback_closes_its_radiator_at_the_target(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", room=15.0, outdoor=-5.0)
    home.room["devices"][-1]["idle_action"] = "setback"
    await home.cycle()
    await home.suspend(allow_fallback=True)
    await home.cycle()
    assert home.boiler_demand == {AREA}
    home.states[TRV].state = "heat"
    home.weather(room=23.0, outdoor=-5.0)
    state = await home.cycle()
    assert state["commanded_mode"] == "idle"
    assert _closed(home)


@pytest.mark.asyncio
async def test_a_head_left_out_takes_no_group_slot(hass, mock_config_entry):
    from .test_device_holds import GROUP, OTHER

    home = Cycle(hass, mock_config_entry, acs=(OTHER, AC))
    home.room["heat_source_strategy"] = "prefer_ac"
    home.states[OTHER] = home.ac("off", hvac_modes=["off", "cool"])  # cannot heat
    home.weather(room=19.5, outdoor=0.3)
    home.coordinator._compressor_manager.load_groups([{**GROUP, "max_active_members": 1}])
    await home.cycle()
    assert home.started(AC)  # the selected head gets the one slot
    assert not home.started(OTHER)


@pytest.mark.asyncio
async def test_radiators_only_stops_a_heating_setback_ac(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, outdoor=10.0)
    home.room["devices"][0]["idle_action"] = "setback"
    await _at(home, 0)
    assert home.started(AC)  # automatic: the AC heats
    home.room["heat_source_strategy"] = "radiators_only"
    await _at(home, 3600)  # past its minimum run
    assert home.states[AC].state == "off"
    assert home.boiler_demand == {AREA}


@pytest.mark.asyncio
async def test_too_cold_and_at_target_on_the_same_tick(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=5.0)
    home.room["heat_source_ac_min_outdoor"] = -10.0
    home.room["devices"][0]["idle_action"] = "setback"
    await _at(home, 0)
    assert home.started(AC)
    home.weather(room=23.0, outdoor=-12.0)  # the controller itself idles the room
    await _at(home, 3600)
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_a_suspension_fallback_needs_a_radiator_that_answers(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", room=15.0, outdoor=-5.0)
    await home.cycle()
    await home.suspend(allow_fallback=True)
    home.states[TRV].state = "unavailable"
    state = await home.cycle()
    assert not home.boiler_demand
    assert state["commanded_mode"] == "idle"


@pytest.mark.asyncio
async def test_ac_only_waiting_for_power_is_no_boiler_wait(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only", **BUDGET)
    home.room["heat_pump_power_watts"] = 800
    home.power(0)
    state = await _at(home, 0)
    assert not home.started(AC)
    assert not home.boiler_demand
    assert state["boiler_wait"] is False


@pytest.mark.asyncio
async def test_a_suspension_fallback_waits_for_the_boiler_with_closed_valves(hass, mock_config_entry):
    home = _home(
        hass,
        mock_config_entry,
        "prefer_ac",
        room=15.0,
        outdoor=-5.0,
        boiler_min_demand_rooms=20,
        boiler_max_wait_minutes=0,
    )
    await home.cycle()
    await home.suspend(allow_fallback=True)
    home.states[TRV].state = "heat"
    state = await home.cycle()
    assert home.boiler_demand == {AREA}  # it still counts towards the quorum
    assert state["boiler_wait"] is True
    assert _closed(home)  # but no valve opens before the boiler runs
    assert not home.started(TRV)


@pytest.mark.asyncio
async def test_radiators_only_stops_the_ac_also_at_the_target(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, outdoor=10.0)
    home.room["devices"][0]["idle_action"] = "setback"
    await _at(home, 0)
    assert home.started(AC)
    home.room["heat_source_strategy"] = "radiators_only"
    home.weather(room=23.0, outdoor=10.0)  # target reached on the same tick
    await _at(home, 3600)
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("aux", ["fan_only", "dry"])
async def test_the_cold_leaves_an_auxiliary_mode_as_automatic_does(hass, mock_config_entry, aux):
    calls = []
    for strategy in (None, "prefer_ac"):
        home = _home(hass, mock_config_entry, strategy, room=23.0, outdoor=-12.0)
        home.room["heat_source_ac_min_outdoor"] = -10.0
        home.states[AC].state = aux
        await _at(home, 3600)
        calls.append(home.calls)
    assert calls[0] == calls[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["prefer_ac", "prefer_radiators", "ac_only", "radiators_only"])
async def test_an_open_window_stops_every_strategy(hass, mock_config_entry, strategy):
    from types import SimpleNamespace

    home = _home(hass, mock_config_entry, strategy, room=15.0)
    home.room.update({"window_sensors": ["binary_sensor.window"], "window_open_delay": 0})
    home.states["binary_sensor.window"] = SimpleNamespace(state="on", attributes={})
    state = await home.cycle()
    assert state["window_open"] is True
    assert not home.started(AC)
    assert not home.started(TRV)
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_switching_to_ac_only_ends_a_radiator_fallback_at_once(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)

    async def offline(seconds):
        home.states[AC].state = "unavailable"
        return await _at(home, seconds)

    await offline(0)
    state = await offline(601)
    assert state["heat_source_reason"] == "fallback_device_unavailable"
    home.room["heat_source_strategy"] = "ac_only"
    home.states[AC].state = "off"  # back, while the boiler run is young
    with patch.object(home.coordinator._boiler_manager, "radiators_must_stay", return_value=True):
        state = await _at(home, 700)
    assert state["heat_source_reason"] == "preferred_heat_pump"  # no radiator hold under ac_only
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_after_a_restart_the_grace_starts_again(hass, mock_config_entry):
    """The outage clock lives in memory: a restart is conservative, it waits once more."""
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    home.states[AC].state = "unavailable"
    await _at(home, 0)
    home.states[AC].state = "unavailable"
    assert (await _at(home, 601))["heat_source_reason"] == "fallback_device_unavailable"
    restarted = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)
    restarted.states[AC].state = "unavailable"
    state = await _at(restarted, 700)
    assert state["heat_source_reason"] == "waiting_preferred_source"
    assert not restarted.boiler_demand


@pytest.mark.asyncio
async def test_both_sources_offline_say_so(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "prefer_ac", outdoor=10.0)

    async def run(seconds):
        home.states[AC].state = home.states[TRV].state = "unavailable"
        return await _at(home, seconds)

    assert (await run(0))["heat_source_reason"] == "waiting_preferred_source"
    state = await run(601)
    assert state["heat_source_reason"] == "no_usable_source"
    assert state["commanded_mode"] == "idle"
    assert not home.boiler_demand


@pytest.mark.asyncio
async def test_ac_only_waiting_for_power_wakes_no_group_master(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, "ac_only", **BUDGET)
    home.room["heat_pump_power_watts"] = 800
    home.power(0)
    state = await _at(home, 0)
    assert not home.started(AC)
    assert state["commanded_mode"] == "idle"
    assert state["power_budget_reason"] == "insufficient_power"
    modes = home.coordinator._collect_member_room_modes(
        [AC], {AREA: state}, {AREA: home.room}, home.store.get_settings()
    )
    assert "heating" not in modes  # the group master is not woken
    home.power(3000)  # a later grant still starts it
    await _at(home, 60)
    assert home.started(AC)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("strategy", "reason"),
    [("prefer_ac", "preferred_heat_pump"), ("prefer_radiators", "preferred_radiators")],
)
async def test_after_the_window_closes_the_strategy_resumes(hass, mock_config_entry, strategy, reason):
    from types import SimpleNamespace

    home = _home(hass, mock_config_entry, strategy, room=15.0, outdoor=10.0)
    home.room.update({"window_sensors": ["binary_sensor.window"], "window_open_delay": 0, "window_close_delay": 0})
    home.states["binary_sensor.window"] = SimpleNamespace(state="on", attributes={})
    assert (await _at(home, 0))["window_open"] is True
    home.states["binary_sensor.window"] = SimpleNamespace(state="off", attributes={})
    state = await _at(home, 60)
    assert state["window_open"] is False
    assert state["heat_source_reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("strategy", "reason"),
    [("prefer_ac", "preferred_heat_pump"), ("prefer_radiators", "preferred_radiators")],
)
async def test_without_an_outdoor_temperature_a_strategy_still_heats(hass, mock_config_entry, strategy, reason):
    home = _home(hass, mock_config_entry, strategy, outdoor=None)
    state = await home.cycle()
    assert home.coordinator.outdoor_temp_effective is None
    assert state["heat_source_reason"] == reason
    assert home.started(AC) or home.boiler_demand
