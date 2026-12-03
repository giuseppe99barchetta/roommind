"""A setpoint rise that restarts a paused compressor waits for the stagger like a start (HS20-02)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.roommind.climate import RoomMindClimate
from custom_components.roommind.const import CLAIM_SETTLE_SECONDS
from custom_components.roommind.utils.climate_commands import START_GATE

from .test_device_holds import AC, AREA, OTHER
from .test_start_reservations import STUDIO, TwoRooms

POWER = "sensor.living_ac_power"


def _home(hass, entry, **attrs):
    home = TwoRooms(hass, entry)
    home.states[AC] = home.ac("heat", temperature=20.0, **attrs)
    home.coordinator._head_area = {AC: AREA, OTHER: STUDIO}
    home.coordinator._power_budget_manager._enabled = True  # As the cycle's update sets it from BUDGET
    return home


def _gate(home, **data):
    return home.coordinator._gate_start("set_temperature", {"entity_id": AC, **data})


def _other_start_pending(home):
    home.coordinator._power_budget_manager.note_start(STUDIO, OTHER)


def test_a_rise_on_an_idle_head_waits_for_another_start(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    _other_start_pending(home)
    assert _gate(home, temperature=22.0) is False
    # The MPC bundles the mode with the setpoint: the same rule
    assert _gate(home, temperature=22.0, hvac_mode="heat") is False


def test_a_rise_passes_with_no_start_pending_and_makes_the_next_wait(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    assert _gate(home, temperature=22.0) is True
    budget = home.coordinator._power_budget_manager
    assert budget.stagger_reason(STUDIO, OTHER) == "start_in_progress"


@pytest.mark.parametrize(
    "attrs,data",
    [
        ({"hvac_action": "heating"}, {"temperature": 22.0}),  # Running: nothing restarts
        ({"hvac_action": "idle"}, {"temperature": 19.0}),  # A lower setpoint
        ({"hvac_action": "idle"}, {"temperature": 20.0}),  # Unchanged
        ({}, {"temperature": 22.0}),  # No action and no power reading: as before
        ({"hvac_action": "idle"}, {"target_temp_low": 21.0, "target_temp_high": 25.0}),
    ],
)
def test_other_setpoint_writes_pass_as_before(hass, mock_config_entry, attrs, data):
    home = _home(hass, mock_config_entry, **attrs)
    _other_start_pending(home)
    assert _gate(home, **data) is True


@pytest.mark.parametrize("watts,allowed", [(30.0, False), (450.0, True)])
def test_without_an_action_the_head_power_tells(hass, mock_config_entry, watts, allowed):
    home = _home(hass, mock_config_entry)
    home.room["devices"] = [{"entity_id": AC, "type": "ac", "role": "auto", "power_sensor_entity_id": POWER}]
    home.states[POWER] = SimpleNamespace(state=str(watts), attributes={"unit_of_measurement": "W"})
    _other_start_pending(home)
    assert _gate(home, temperature=22.0) is allowed


def test_the_setpoint_after_its_own_mode_is_the_same_start(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    import time

    home.coordinator._start_dispatched[AC] = time.monotonic() - CLAIM_SETTLE_SECONDS / 2
    _other_start_pending(home)
    assert _gate(home, temperature=22.0) is True


def test_without_a_power_budget_nothing_changes(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    home.coordinator._power_budget_manager._enabled = False
    _other_start_pending(home)
    assert _gate(home, temperature=22.0) is True


def _manual(home, controlled):
    home.coordinator._live_climate_control_active = MagicMock(return_value=controlled)
    home.coordinator.async_request_refresh = AsyncMock()
    hass = home.hass
    hass.data["roommind"]["store"].async_update_room = AsyncMock()
    hass.data["roommind"][START_GATE] = home.coordinator._gate_start
    entity = RoomMindClimate(home.coordinator, AREA)
    entity.hass = hass
    home.room["room_hvac_mode"] = "heat"
    return entity


@pytest.mark.asyncio
async def test_a_refused_manual_rise_says_so_when_nothing_resends_it(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    entity = _manual(home, controlled=False)
    _other_start_pending(home)
    with pytest.raises(ValueError, match="not admitted now"):
        await entity._async_apply_manual_temperature(HVACMode.HEAT, 22.0, 26.0)
    assert not [c for c in home.calls if c[2].get("entity_id") == AC]


@pytest.mark.asyncio
async def test_a_refused_manual_rise_under_control_is_left_to_the_next_cycle(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    entity = _manual(home, controlled=True)
    _other_start_pending(home)
    await entity._async_apply_manual_temperature(HVACMode.HEAT, 22.0, 26.0)
    assert not [c for c in home.calls if c[2].get("entity_id") == AC]


@pytest.mark.asyncio
async def test_an_admitted_manual_rise_reaches_the_head(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    entity = _manual(home, controlled=False)
    await entity._async_apply_manual_temperature(HVACMode.HEAT, 22.0, 26.0)
    assert [c for c in home.calls if c[2].get("entity_id") == AC]


def _rises(home):
    return [d for _, s, d in home.calls if s == "set_temperature" and d.get("entity_id") == AC]


@pytest.mark.asyncio
async def test_in_real_cycles_a_refused_rise_goes_out_after_the_other_start_shows(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    home.states[AC] = home.ac("heat", temperature=24.0, hvac_action="idle")  # Paused at its setpoint
    home.weather(room=18.0, outdoor=5.0)
    await home.cycle()
    assert home.states[OTHER].state == "heat"  # The studio's start, not in the meter yet
    home.states[AC].attributes["temperature"] = 16.0  # Lowered meanwhile: the controller raises it
    await home.cycle()
    assert _rises(home) == []  # Would restart its compressor beside the pending start
    home.meter(1200)
    await home.cycle()
    assert _rises(home) and _rises(home)[0]["temperature"] > 16.0


def test_a_boiler_stand_in_refused_at_its_command_is_no_group_demand(hass, mock_config_entry):
    """HS25-02: a stand-in head that did not start must not keep its group's demand."""
    home = _home(hass, mock_config_entry)
    home.states[AC].state = "off"
    home.coordinator._boiler_standin_acs[AREA] = {AC}
    _other_start_pending(home)
    assert home.coordinator._gate_start("set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"}) is False
    assert home.coordinator._boiler_standin_acs[AREA] == set()


AC2 = "climate.living_ac_2"


def test_a_rooms_second_head_sees_the_first_heads_pending_start(hass, mock_config_entry):
    """HS20-01 through the command gate: the room's own pending start counts for its other head."""
    home = TwoRooms(hass, mock_config_entry, watts=2000)
    home.room["devices"] = [{"entity_id": eid, "type": "ac", "role": "auto"} for eid in (AC, AC2)]
    home.states[AC] = home.ac("off")
    home.states[AC2] = home.ac("off")
    coordinator = home.coordinator
    coordinator._head_area = {AC: AREA, AC2: AREA, OTHER: STUDIO}
    budget = coordinator._power_budget_manager
    budget._enabled, budget._available, budget._meter_changed = True, 2800.0, None

    assert coordinator._gate_start("set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"}) is True
    assert budget._starts[AREA].parts == {AC: 2000}
    budget._last_start = None  # The meter moved for another load: only the power is left to hold it
    assert coordinator._gate_start("set_hvac_mode", {"entity_id": AC2, "hvac_mode": "heat"}) is False
    assert budget.denial(AREA) == "insufficient_power"


@pytest.mark.asyncio
async def test_a_refused_setpoint_after_a_mode_change_says_so_without_control(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, hvac_action="idle")
    home.states[AC].attributes["hvac_modes"] = ["off", "heat", "cool"]
    entity = _manual(home, controlled=False)
    entity._logical_targets = MagicMock(return_value=(22.0, 26.0))
    _other_start_pending(home)
    with pytest.raises(ValueError, match="not admitted now"):
        await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert not [c for c in home.calls if c[1] == "set_temperature" and c[2].get("entity_id") == AC]
    # The mode went out, so it is saved; only the setpoint is missing
    home.hass.data["roommind"]["store"].async_update_room.assert_awaited()
