"""The compressor min-run hold passes on a deliberately changed target (#436)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.const import MODE_HEATING, MODE_IDLE, TargetTemps
from custom_components.roommind.control.mpc_controller import MPCController
from custom_components.roommind.control.thermal_model import RoomModelManager
from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan

from .conftest import build_hass, make_room

AC = "climate.ac"
HELD = {AC}
COMFORT = TargetTemps(heat=21.0, cool=27.0)


def _state(hvac="heat", **attrs):
    state = MagicMock()
    state.state = hvac
    state.attributes = {
        "hvac_modes": ["heat_cool", "heat", "cool", "off"],
        "min_temp": 16.0,
        "max_temp": 30.0,
        "temperature": 29.5,
        **attrs,
    }
    return state


def _setup(state, *, room=None, fahrenheit=False):
    hass = build_hass()
    if fahrenheit:
        hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT
    hass.states.get = MagicMock(return_value=state)
    ctrl = MPCController(
        hass,
        room or make_room(thermostats=[], acs=[AC]),
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=True,
    )
    return hass, ctrl


def _sent(hass):
    return [c[0][2] for c in hass.services.async_call.call_args_list if c[0][1] == "set_temperature"]


async def _run_active(hass, ctrl, mode, targets, **kwargs):
    """An active cycle whose command really goes out: the device does not report the setpoint yet."""
    state = hass.states.get(AC)
    shown = None if state is None else state.attributes.get("temperature")
    if state is not None:
        state.attributes["temperature"] = None
    try:
        await ctrl.async_apply(mode, targets, power_fraction=1.0, **kwargs)
    finally:
        if state is not None:
            state.attributes["temperature"] = shown


async def _start_then_hold(hass, ctrl, held_targets, *, current_temp=21.3, started_with=COMFORT):
    """Heat with *started_with*, then hold for min-run with *held_targets*; returns what the hold sent."""
    await ctrl.async_apply(MODE_HEATING, started_with, power_fraction=1.0, current_temp=19.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, held_targets, current_temp=current_temp, compressor_forced_on=HELD)
    return _sent(hass)


@pytest.mark.asyncio
async def test_unchanged_target_sends_nothing():
    hass, ctrl = _setup(_state())
    assert await _start_then_hold(hass, ctrl, COMFORT) == []


@pytest.mark.asyncio
async def test_without_an_active_command_on_record_sends_nothing():
    """After a reload the previous target is unknown: stay silent, as for a reached target."""
    hass, ctrl = _setup(_state())
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=17.0, cool=27.0), current_temp=17.3, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_lowered_heat_target_is_sent_without_hvac_mode():
    hass, ctrl = _setup(_state())
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=19.5)
    assert call["temperature"] == 17.0
    assert "hvac_mode" not in call
    assert [c for c in hass.services.async_call.call_args_list if c[0][1] == "set_hvac_mode"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("offsets", "expected"), [(None, 17.0), (lambda eid, intent: 2.0, 19.0)])
async def test_changed_target_in_a_hold_carries_the_head_offset_only_when_on(offsets, expected):
    """A retarget is a setpoint like any other: shifted by the unit's learned head offset (#461)."""
    hass, ctrl = _setup(_state())
    ctrl._head_offsets = offsets
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=19.5)
    assert call["temperature"] == expected


@pytest.mark.asyncio
async def test_overshoot_stop_in_a_hold_is_not_shifted():
    """Past the cooling target a heating unit must stop: the plain heat target goes out, no offset."""
    hass, ctrl = _setup(_state())
    ctrl._head_offsets = lambda eid, intent: 4.0
    (call,) = await _start_then_hold(
        hass, ctrl, TargetTemps(heat=20.0, cool=23.0), current_temp=23.0, started_with=TargetTemps(heat=20.0, cool=23.0)
    )
    assert call["temperature"] == 20.0


@pytest.mark.asyncio
async def test_change_is_sent_once_while_the_hold_continues():
    hass, ctrl = _setup(_state())
    lowered = TargetTemps(heat=17.0, cool=27.0)
    assert len(await _start_then_hold(hass, ctrl, lowered, current_temp=19.5)) == 1
    hass.services.async_call.reset_mock()
    # the next cycle still holds and the device still reports its boost setpoint: nothing new to say
    await ctrl.async_apply(MODE_IDLE, lowered, current_temp=19.5, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_float_noise_is_not_a_change():
    hass, ctrl = _setup(_state())
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=21.01, cool=27.0)) == []


@pytest.mark.asyncio
async def test_other_side_changing_does_not_drop_a_heating_unit():
    """Editing the cooling target while the unit heats must not send the heating target (#436)."""
    hass, ctrl = _setup(_state("heat"))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=21.0, cool=25.0)) == []


@pytest.mark.asyncio
async def test_cooling_unit_follows_the_cool_side_only():
    hass, ctrl = _setup(_state("cool", temperature=16.0))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=26.8) == []
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=17.0, cool=29.0), current_temp=28.0, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [29.0]


@pytest.mark.asyncio
async def test_mold_prevention_raise_counts_as_a_change():
    """The delta is stepped and has hysteresis, so it is passed on like any other change."""
    hass, ctrl = _setup(_state())
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=22.0, cool=27.0), current_temp=22.5)
    assert call["temperature"] == 22.0


@pytest.mark.asyncio
@pytest.mark.parametrize("hvac", ["off", "fan_only", "dry", "unknown"])
async def test_device_not_heating_or_cooling_is_left_alone(hvac):
    hass, ctrl = _setup(_state(hvac))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=19.5) == []


@pytest.mark.asyncio
async def test_device_without_state_is_left_alone():
    hass, ctrl = _setup(None)
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=19.5) == []


@pytest.mark.asyncio
async def test_target_removed_on_the_regulated_side_sends_nothing():
    hass, ctrl = _setup(_state("heat"))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=None, cool=27.0)) == []


@pytest.mark.asyncio
async def test_value_is_clamped_to_the_device_limits():
    hass, ctrl = _setup(_state(min_temp=16.0))
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=15.0, cool=27.0), current_temp=19.5)
    assert call["temperature"] == 16.0


@pytest.mark.asyncio
async def test_managed_mode_records_the_target_of_the_active_command():
    hass = build_hass()
    hass.states.get = MagicMock(return_value=_state("heat"))
    ctrl = MPCController(
        hass,
        make_room(thermostats=[], acs=[AC], climate_mode="auto"),
        model_manager=RoomModelManager(),
        outdoor_temp=5.0,
        settings={},
        has_external_sensor=False,
    )
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=19.5)
    assert call["temperature"] == 17.0


@pytest.mark.asyncio
async def test_cooling_records_the_target_of_the_active_command():
    hass, ctrl = _setup(_state("cool", temperature=16.0))
    await ctrl.async_apply("cooling", COMFORT, power_fraction=1.0, current_temp=29.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=21.0, cool=29.0), current_temp=28.0, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [29.0]


# --- heat_cool / auto: never a single value of the wrong side (#284) ---------------


@pytest.mark.asyncio
@pytest.mark.parametrize("hvac", ["heat_cool", "auto"])
async def test_single_setpoint_inside_the_new_band_sends_nothing(hvac):
    """Eco band 17-27, room at 21: a single 17 would cool the room."""
    hass, ctrl = _setup(_state(hvac))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=21.0) == []


@pytest.mark.asyncio
async def test_single_setpoint_below_the_new_heat_target_sends_it():
    hass, ctrl = _setup(_state("heat_cool"))
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=23.0, cool=27.0), current_temp=20.0)
    assert call["temperature"] == 23.0


@pytest.mark.asyncio
async def test_single_setpoint_above_the_new_cool_target_sends_it():
    hass, ctrl = _setup(_state("heat_cool", temperature=16.0))
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=25.0), current_temp=26.0)
    assert call["temperature"] == 25.0


@pytest.mark.asyncio
async def test_single_setpoint_without_room_temp_sends_nothing():
    hass, ctrl = _setup(_state("heat_cool"))
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=27.0), current_temp=None) == []


@pytest.mark.asyncio
async def test_range_device_gets_the_band():
    hass, ctrl = _setup(_state("heat_cool", target_temp_low=20.0, target_temp_high=24.0))
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=26.0), current_temp=21.0)
    assert (call["target_temp_low"], call["target_temp_high"]) == (17.0, 26.0)
    assert "temperature" not in call


@pytest.mark.asyncio
async def test_range_device_parks_a_missing_side_on_its_limit():
    hass, ctrl = _setup(_state("heat_cool", target_temp_low=20.0, target_temp_high=24.0))
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=None), current_temp=21.0)
    assert (call["target_temp_low"], call["target_temp_high"]) == (17.0, 30.0)


@pytest.mark.asyncio
async def test_range_device_in_fahrenheit_mixes_no_units():
    """A °F device limit next to a °C target must be compared in °F (86 °F max, 17 °C = 62.6 °F)."""
    hass, ctrl = _setup(
        _state("heat_cool", target_temp_low=68.0, target_temp_high=75.0, min_temp=61.0, max_temp=86.0),
        fahrenheit=True,
    )
    (call,) = await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=None), current_temp=21.0)
    # 62.6 °F, snapped to the device's whole °F by the fork's step rounding (d3a19bc5)
    assert call["target_temp_low"] == pytest.approx(63.0)
    assert call["target_temp_high"] == 86.0


@pytest.mark.asyncio
async def test_range_device_without_the_limit_it_needs_sends_nothing():
    state = _state("heat_cool", target_temp_low=20.0, target_temp_high=24.0)
    del state.attributes["min_temp"]
    hass, ctrl = _setup(state)
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=None, cool=26.0), current_temp=21.0) == []


# --- orchestrated branch: AC parked by the heat-source plan ---------------------------


def _parked_plan():
    return HeatSourcePlan(
        commands=[DeviceCommand(AC, "primary", "ac", False, 0.0, "test")], active_sources="none", reason="test"
    )


def _active_plan():
    return HeatSourcePlan(
        commands=[DeviceCommand(AC, "primary", "ac", True, 1.0, "test")], active_sources="primary", reason="test"
    )


async def _orchestrated(hass, ctrl, held_targets):
    await ctrl.async_apply(
        MODE_HEATING, COMFORT, power_fraction=1.0, current_temp=19.0, heat_source_plan=_active_plan()
    )
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(
        MODE_HEATING,
        held_targets,
        power_fraction=1.0,
        current_temp=19.5,
        heat_source_plan=_parked_plan(),
        compressor_forced_on=HELD,
    )
    return hass.services.async_call.call_args_list


@pytest.mark.asyncio
async def test_orchestrated_parked_ac_follows_a_changed_target():
    hass, ctrl = _setup(_state("heat"))
    calls = await _orchestrated(hass, ctrl, TargetTemps(heat=17.0, cool=27.0))
    assert [(c[0][1], c[0][2].get("temperature"), c[0][2].get("hvac_mode")) for c in calls] == [
        ("set_temperature", 17.0, None)
    ]


@pytest.mark.asyncio
async def test_orchestrated_parked_ac_with_an_unchanged_target_gets_nothing():
    hass, ctrl = _setup(_state("heat"))
    assert await _orchestrated(hass, ctrl, COMFORT) == []


@pytest.mark.asyncio
async def test_orchestrated_parked_ac_reporting_off_is_not_switched_on_again():
    hass, ctrl = _setup(_state("off"))
    assert await _orchestrated(hass, ctrl, TargetTemps(heat=17.0, cool=27.0)) == []


# --- past the far side of the band: no boost into the other mode -------------------


@pytest.mark.asyncio
async def test_heating_hold_ends_once_the_room_reaches_the_cool_target():
    """Band 21/22.5, room at 22.6: the boost would flip the unit to cooling after the min-run."""
    hass, ctrl = _setup(_state("heat"))
    band = TargetTemps(heat=21.0, cool=22.5)
    (call,) = await _start_then_hold(hass, ctrl, band, current_temp=22.6, started_with=band)
    assert call["temperature"] == 21.0
    assert "hvac_mode" not in call


@pytest.mark.asyncio
async def test_heating_hold_keeps_the_boost_up_to_the_margin():
    hass, ctrl = _setup(_state("heat"))
    band = TargetTemps(heat=21.0, cool=22.5)
    assert await _start_then_hold(hass, ctrl, band, current_temp=21.4, started_with=band) == []


@pytest.mark.asyncio
async def test_heating_hold_overshoot_is_sent_once():
    hass, ctrl = _setup(_state("heat"))
    band = TargetTemps(heat=21.0, cool=22.5)
    assert len(await _start_then_hold(hass, ctrl, band, current_temp=22.6, started_with=band)) == 1
    hass.services.async_call.reset_mock()
    hass.states.get = MagicMock(return_value=_state("heat", temperature=21.0))
    await ctrl.async_apply(MODE_IDLE, band, current_temp=22.8, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_cooling_hold_ends_once_the_room_reaches_the_heat_target():
    hass, ctrl = _setup(_state("cool", temperature=16.0))
    band = TargetTemps(heat=21.0, cool=22.5)
    await ctrl.async_apply("cooling", band, power_fraction=1.0, current_temp=24.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=20.9, compressor_forced_on=HELD)
    # 22.5 on a device showing whole degrees is snapped to 23 by the fork's step rounding (d3a19bc5)
    assert [c["temperature"] for c in _sent(hass)] == [23.0]


@pytest.mark.asyncio
async def test_heat_only_room_never_cares_about_the_cool_target():
    room = make_room(thermostats=[], acs=[AC], climate_mode="heat_only")
    hass, ctrl = _setup(_state("heat"), room=room)
    band = TargetTemps(heat=21.0, cool=22.5)
    # throttled to what the unit reads, never sent the bare target
    calls = await _start_then_hold(hass, ctrl, band, current_temp=23.0, started_with=band)
    assert [c["temperature"] for c in calls] == [23.0]


@pytest.mark.asyncio
async def test_cool_only_room_never_cares_about_the_heat_target():
    room = make_room(thermostats=[], acs=[AC], climate_mode="cool_only")
    hass, ctrl = _setup(_state("cool", temperature=16.0), room=room)
    band = TargetTemps(heat=21.0, cool=24.0)
    await ctrl.async_apply("cooling", band, power_fraction=1.0, current_temp=26.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=20.0, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [20.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("room_temp", "sends"), [(21.0, False), (21.2, False), (21.4, False), (21.5, True), (22.0, True)]
)
async def test_single_point_target_needs_the_margin_before_the_heating_hold_ends(room_temp, sends):
    """heat == cool (schedule block with one temperature): reaching the target is not an overshoot (#436)."""
    hass, ctrl = _setup(_state("heat"))
    point = TargetTemps(heat=21.0, cool=21.0)
    calls = await _start_then_hold(hass, ctrl, point, current_temp=room_temp, started_with=point)
    assert [c["temperature"] for c in calls] == ([21.0] if sends else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("room_temp", "sends"), [(21.0, False), (20.8, False), (20.6, False), (20.5, True), (20.0, True)]
)
async def test_single_point_target_needs_the_margin_before_the_cooling_hold_ends(room_temp, sends):
    hass, ctrl = _setup(_state("cool", temperature=16.0))
    point = TargetTemps(heat=21.0, cool=21.0)
    await ctrl.async_apply("cooling", point, power_fraction=1.0, current_temp=24.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, point, current_temp=room_temp, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == ([21.0] if sends else [])


@pytest.mark.asyncio
async def test_band_wider_than_the_margin_still_ends_at_the_cool_target():
    hass, ctrl = _setup(_state("heat"))
    band = TargetTemps(heat=21.0, cool=22.5)
    # Past heat + margin the unit is throttled first; at the cool target it gets the plain target
    calls = await _start_then_hold(hass, ctrl, band, current_temp=22.4, started_with=band)
    # the fork's step fallback for an AC without target_temp_step is 1.0 (upstream 0.5)
    assert [c["temperature"] for c in calls] == [23.0]
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=22.5, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [21.0]


@pytest.mark.asyncio
async def test_hold_never_commands_an_ac_the_power_budget_blocked():
    """W1.2 acceptance: a budget-blocked AC is excluded before the hold, even with a retarget pending."""
    hass, ctrl = _setup(_state("heat", temperature=29.5))
    await ctrl.async_apply("heating", TargetTemps(heat=21.0, cool=24.0), power_fraction=1.0, current_temp=19.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(
        MODE_IDLE,
        TargetTemps(heat=17.0, cool=24.0),
        current_temp=20.5,
        compressor_forced_on=HELD,
        exclude_eids={AC},
    )
    assert hass.services.async_call.call_args_list == []


@pytest.mark.asyncio
async def test_failed_retarget_is_tried_again_next_cycle():
    """A set_temperature that fails must not mark the new target as delivered."""
    hass, ctrl = _setup(_state())
    lowered = TargetTemps(heat=17.0, cool=27.0)
    await ctrl.async_apply(MODE_HEATING, COMFORT, power_fraction=1.0, current_temp=19.0)
    hass.services.async_call.reset_mock()
    hass.services.async_call.side_effect = RuntimeError("radio down")
    await ctrl.async_apply(MODE_IDLE, lowered, current_temp=19.5, compressor_forced_on=HELD)
    assert len(_sent(hass)) == 1  # tried, failed
    hass.services.async_call.reset_mock()
    hass.services.async_call.side_effect = None
    await ctrl.async_apply(MODE_IDLE, lowered, current_temp=19.5, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [17.0]


@pytest.mark.asyncio
async def test_range_device_without_limits_keeps_the_retarget_pending():
    """Missing min/max: nothing is sent and the change stays pending until the limits are known."""
    state = _state("heat_cool", target_temp_low=20.0, target_temp_high=24.0)
    del state.attributes["max_temp"]
    hass, ctrl = _setup(state)
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=17.0, cool=None), current_temp=21.0) == []
    state.attributes["max_temp"] = 30.0
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, TargetTemps(heat=17.0, cool=None), current_temp=21.0, compressor_forced_on=HELD)
    (call,) = _sent(hass)
    assert (call["target_temp_low"], call["target_temp_high"]) == (17.0, 30.0)


def _heat_only():
    return make_room(thermostats=[], acs=[AC], climate_mode="heat_only")


@pytest.mark.asyncio
async def test_heat_only_hold_throttles_to_the_unit_reading_rounded_up():
    """Room 0.6 K over target, unit reads 1.5 K warm: setpoint = its reading, up to the next step (#436)."""
    hass, ctrl = _setup(
        _state("heat", temperature=29.0, target_temp_step=1.0, current_temperature=23.1), room=_heat_only()
    )
    calls = await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.6)
    assert [c["temperature"] for c in calls] == [24.0]
    assert "hvac_mode" not in calls[0]


@pytest.mark.asyncio
async def test_heat_only_hold_keeps_the_boost_within_the_margin():
    hass, ctrl = _setup(_state("heat", current_temperature=22.9), room=_heat_only())
    assert await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.4) == []


@pytest.mark.asyncio
async def test_throttle_never_raises_a_small_held_setpoint():
    """A held proportional setpoint below the unit's reading already runs at minimum: nothing to send."""
    hass, ctrl = _setup(
        _state("heat", temperature=23.0, target_temp_step=1.0, current_temperature=23.4), room=_heat_only()
    )
    assert await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.8) == []


@pytest.mark.asyncio
async def test_throttle_without_a_unit_reading_uses_the_room():
    hass, ctrl = _setup(_state("heat", temperature=29.0), room=_heat_only())
    calls = await _start_then_hold(hass, ctrl, COMFORT, current_temp=22.2)
    assert [c["temperature"] for c in calls] == [23.0]  # fork AC step fallback 1.0 (upstream 0.5)


@pytest.mark.asyncio
async def test_throttle_is_sent_once_per_hold_and_again_in_the_next_one():
    """No following the room up and down (#416); a new hold may throttle again."""
    hass, ctrl = _setup(_state("heat", current_temperature=23.0), room=_heat_only())  # never confirms
    counts = []
    await _run_active(hass, ctrl, MODE_HEATING, COMFORT, current_temp=19.0)
    for temp in (21.6, 21.9, 21.2, 21.7):
        hass.services.async_call.reset_mock()
        await ctrl.async_apply(MODE_IDLE, COMFORT, current_temp=temp, compressor_forced_on=HELD)
        counts.append(len(_sent(hass)))
    assert counts == [1, 0, 0, 0]
    await _run_active(hass, ctrl, MODE_HEATING, COMFORT, current_temp=19.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, COMFORT, current_temp=21.6, compressor_forced_on=HELD)
    assert len(_sent(hass)) == 1


@pytest.mark.asyncio
async def test_failed_throttle_is_retried_next_cycle():
    hass, ctrl = _setup(_state("heat", current_temperature=23.0), room=_heat_only())
    await _run_active(hass, ctrl, MODE_HEATING, COMFORT, current_temp=19.0)
    hass.services.async_call.side_effect = RuntimeError("device offline")
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, COMFORT, current_temp=21.6, compressor_forced_on=HELD)
    assert len(_sent(hass)) == 1
    hass.services.async_call.side_effect = None
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, COMFORT, current_temp=21.6, compressor_forced_on=HELD)
    assert len(_sent(hass)) == 1


@pytest.mark.asyncio
async def test_no_throttle_after_a_lowered_target_went_out():
    """The plain eco target is already below any throttle level; raising it again would undo the change."""
    hass, ctrl = _setup(_state("heat", current_temperature=20.0), room=_heat_only())
    eco = TargetTemps(heat=17.0, cool=27.0)
    assert [c["temperature"] for c in await _start_then_hold(hass, ctrl, eco, current_temp=19.5)] == [17.0]
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, eco, current_temp=19.5, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_cool_only_hold_throttles_to_the_unit_reading_rounded_down():
    room = make_room(thermostats=[], acs=[AC], climate_mode="cool_only")
    hass, ctrl = _setup(_state("cool", temperature=16.0, target_temp_step=1.0, current_temperature=22.6), room=room)
    band = TargetTemps(heat=None, cool=24.0)
    await _run_active(hass, ctrl, "cooling", band, current_temp=26.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=23.4, compressor_forced_on=HELD)
    assert [c["temperature"] for c in _sent(hass)] == [22.0]
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=23.6, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_throttle_in_fahrenheit_uses_device_units():
    hass, ctrl = _setup(
        _state("heat", temperature=86.0, min_temp=61.0, max_temp=86.0, current_temperature=72.4),
        room=_heat_only(),
        fahrenheit=True,
    )
    calls = await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.6)
    # whole °F device: 72.4 rounds up to 73, above the 69.8 °F target
    assert [c["temperature"] for c in calls] == [73.0]


@pytest.mark.asyncio
async def test_throttle_uses_the_last_sent_setpoint_when_the_unit_shows_none():
    hass, ctrl = _setup(_state("heat", current_temperature=22.8), room=_heat_only())
    hass.states.get(AC).attributes["temperature"] = None
    calls = await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.6)
    assert [c["temperature"] for c in calls] == [23.0]


@pytest.mark.asyncio
async def test_throttle_without_any_known_setpoint_sends_nothing():
    hass, ctrl = _setup(_state("heat", current_temperature=22.8), room=_heat_only())
    hass.states.get(AC).attributes["temperature"] = None
    await ctrl.async_apply(MODE_IDLE, COMFORT, current_temp=21.6, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_throttle_skips_an_unreadable_unit_value():
    hass, ctrl = _setup(_state("heat", current_temperature="n/a"), room=_heat_only())
    assert await _start_then_hold(hass, ctrl, COMFORT, current_temp=21.6) == []


@pytest.mark.asyncio
async def test_throttle_needs_the_target_of_the_regulated_side():
    hass, ctrl = _setup(_state("heat", current_temperature=23.0), room=_heat_only())
    assert await _start_then_hold(hass, ctrl, TargetTemps(heat=None, cool=27.0), current_temp=21.6) == []
    await ctrl._async_hold_modulate(AC, hass.states.get(AC), TargetTemps(heat=None, cool=27.0), 21.6)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_cooling_throttle_never_lowers_a_mild_held_setpoint():
    room = make_room(thermostats=[], acs=[AC], climate_mode="cool_only")
    hass, ctrl = _setup(_state("cool", temperature=22.0, target_temp_step=1.0, current_temperature=22.4), room=room)
    band = TargetTemps(heat=None, cool=24.0)
    await _run_active(hass, ctrl, "cooling", band, current_temp=26.0)
    hass.services.async_call.reset_mock()
    await ctrl.async_apply(MODE_IDLE, band, current_temp=23.2, compressor_forced_on=HELD)
    assert _sent(hass) == []


@pytest.mark.asyncio
async def test_auto_room_hold_throttles_past_the_heat_target_too():
    """Fork decision (W1-04): an auto room with a wide band is throttled at heat + margin, not only at the cool side."""
    hass, ctrl = _setup(_state("heat", temperature=29.0, target_temp_step=1.0, current_temperature=23.1))
    calls = await _start_then_hold(hass, ctrl, TargetTemps(heat=21.0, cool=26.0), current_temp=21.6)
    assert [c["temperature"] for c in calls] == [24.0]


# --- running on near the target (optional) -----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("room_temp", [20.9, 21.0, 21.2])
async def test_an_ac_that_runs_on_is_throttled_at_once(room_temp):
    """The held boost would carry the room over the target within minutes."""
    hass, ctrl = _setup(_state("heat", current_temperature=23.0))
    await ctrl.async_apply(MODE_HEATING, COMFORT, power_fraction=1.0, current_temp=19.0)
    hass.services.async_call.reset_mock()
    for _ in range(2):
        await ctrl.async_apply(
            MODE_IDLE, COMFORT, current_temp=room_temp, compressor_forced_on=HELD, modulating_eids=HELD
        )
    assert [c["temperature"] for c in _sent(hass)] == [23.0]  # once
