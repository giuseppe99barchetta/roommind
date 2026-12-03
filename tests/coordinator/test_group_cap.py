"""Replays of 2 Dec 21:56 (three heads after a restart) and the group cap in real cycles."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.roommind.utils.climate_commands import async_climate_call

from .test_device_holds import AC, AREA, OTHER
from .test_device_holds_cycle import TEMP as TEMP_LIVING
from .test_start_reservations import STUDIO, TwoRooms

CAMERA, CAMERA_AC, CAMERA_TEMP = "camera", "climate.camera_ac", "sensor.camera_temp"
REPAIRS = "custom_components.roommind.repairs.async_sync_room_issues"


class ThreeRooms(TwoRooms):
    """Three cold rooms, one head each, all on one outdoor unit (multi-split)."""

    def __init__(self, hass, entry, *, cap=2, watts=500, **settings):
        group = {"id": "g", "name": "Outdoor", "members": [AC, OTHER, CAMERA_AC], "max_active_members": cap}
        super().__init__(hass, entry, watts=watts, compressor_groups=[group], **settings)
        self.camera = {
            **self.studio,
            "area_id": CAMERA,
            "acs": [CAMERA_AC],
            "devices": [{"entity_id": CAMERA_AC, "type": "ac", "role": "auto"}],
            "temperature_sensor": CAMERA_TEMP,
        }
        self.rooms[CAMERA] = self.camera
        self.states[CAMERA_AC] = self.ac("off")
        self.states[CAMERA_TEMP] = SimpleNamespace(state="18.0", attributes={"unit_of_measurement": "°C"})
        self.states[AC].state = self.states[OTHER].state = "off"

    async def cycle(self):
        with patch(REPAIRS, AsyncMock()):
            return await super().cycle()

    def running(self):
        return {eid for eid in (AC, OTHER, CAMERA_AC) if self.states[eid].state == "heat"}


@pytest.mark.asyncio
async def test_three_cold_heads_start_one_meter_reading_apart_and_at_most_two(hass, mock_config_entry):
    """2 Dec 21:56: after a restart all three started in one cycle, 0.8 -> 4.35 kW, the supply tripped."""
    home = ThreeRooms(hass, mock_config_entry)
    await home.cycle()
    assert len(home.running()) == 1
    for watts in (700, 900):  # Each new meter value lets one more start
        home.meter(watts)
        await home.cycle()
    assert len(home.running()) == 2
    home.meter(1100)
    data = await home.cycle()
    assert len(home.running()) == 2
    waiting = next(
        area for area, eid in ((AREA, AC), (STUDIO, OTHER), (CAMERA, CAMERA_AC)) if eid not in home.running()
    )
    assert data["rooms"][waiting]["compressor_protection_reason"] == "max_active"


@pytest.mark.asyncio
async def test_after_a_restart_running_heads_hold_their_slots(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry)
    home.states[AC].state = home.states[OTHER].state = "heat"  # Running before the restart
    data = await home.cycle()
    assert home.states[CAMERA_AC].state == "off"
    assert data["rooms"][CAMERA]["compressor_protection_reason"] == "max_active"


@pytest.mark.asyncio
async def test_without_a_cap_starts_are_still_one_at_a_time(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry, cap=0)
    for watts in (500, 700, 900):
        home.meter(watts)
        await home.cycle()
    assert len(home.running()) == 3


@pytest.mark.asyncio
async def test_an_auto_only_head_is_gated_mode_and_setpoint_together(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry, cap=1)
    await home.cycle()
    (first,) = home.running()
    other = next(eid for eid in (AC, OTHER, CAMERA_AC) if eid != first)
    home.states[other] = SimpleNamespace(state="off", attributes={"hvac_modes": ["off", "auto"]})
    home.calls.clear()
    assert not await async_climate_call(hass, "set_hvac_mode", {"entity_id": other, "hvac_mode": "auto"})
    assert not await async_climate_call(
        hass, "set_temperature", {"entity_id": other, "temperature": 22, "hvac_mode": "auto"}
    )
    assert home.calls == []
    # A setpoint alone on an off head starts nothing and is not gated
    assert await async_climate_call(hass, "set_temperature", {"entity_id": other, "temperature": 22})


@pytest.mark.asyncio
async def test_a_mode_and_its_setpoint_pass_as_one_start(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry)
    home.obey = False  # The device reports its start late
    await home.cycle()
    started = [eid for eid in (AC, OTHER, CAMERA_AC) if home.started(eid)]
    assert len(started) == 1
    services = [service for _, service, data in home.calls if data.get("entity_id") == started[0]]
    assert "set_temperature" in services


@pytest.mark.asyncio
async def test_a_manual_start_of_a_third_head_is_refused_with_the_reason(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry, power_budget_enabled=False)
    home.states[AC].state = home.states[OTHER].state = "heat"
    with pytest.raises(ValueError, match="most units"):
        home.entity(CAMERA)._manual_activation_guard("heat")


@pytest.mark.asyncio
async def test_the_preview_follows_the_cap_and_one_start_at_a_time(hass, mock_config_entry):
    from custom_components.roommind.services.control_preview import build_control_preview

    home = ThreeRooms(hass, mock_config_entry, cap=1)
    await home.cycle()  # Fills the meter state and the group
    home.states[AC].state = home.states[OTHER].state = home.states[CAMERA_AC].state = "off"
    home.coordinator._compressor_manager.get_state("g").active_members.clear()
    home.coordinator._power_budget_manager._last_start = None
    home.coordinator._power_budget_manager._starts.clear()
    preview = build_control_preview(hass, home.store.get_settings(), home.rooms, home.coordinator, "heating")
    reasons = sorted(room["reason"] for room in preview["rooms"].values())
    # The first ranked room may start; the next ones meet the full group
    assert reasons == ["eligible", "max_active", "max_active"]
    home.coordinator._compressor_manager.load_groups([])
    preview = build_control_preview(hass, home.store.get_settings(), home.rooms, home.coordinator, "heating")
    reasons = sorted(room["reason"] for room in preview["rooms"].values())
    assert reasons == ["eligible", "start_in_progress", "start_in_progress"]


@pytest.mark.asyncio
async def test_a_stop_reported_late_is_not_restarted(hass, mock_config_entry):
    """Hisense via the cloud: after RoomMind's OFF the head still shows heat for a while."""
    home = ThreeRooms(hass, mock_config_entry, cap=0)
    home.obey = False
    home.states[AC].state = "heat"
    await home.cycle()  # Running and adopted
    group = home.coordinator._compressor_manager.get_state("g")
    group.compressor_on_since -= 3600  # Long past its minimum run
    for eid in group.member_started_at:
        group.member_started_at[eid] -= 3600
    home.states[TEMP_LIVING] = SimpleNamespace(state="25.0", attributes={"unit_of_measurement": "°C"})
    await home.cycle()  # Warm: RoomMind sends OFF, the head still shows heat
    assert ("set_hvac_mode", {"entity_id": AC, "hvac_mode": "off"}) in [(s, d) for _, s, d in home.calls]
    for _ in range(3):
        await home.cycle()
        assert not home.started(AC)
        assert not home.coordinator._compressor_manager.check_must_stay_active(AC)


@pytest.mark.asyncio
async def test_a_start_onto_a_settled_run_is_measured_as_a_join(hass, mock_config_entry):
    import time

    home = ThreeRooms(hass, mock_config_entry, cap=0)
    home.states[AC] = SimpleNamespace(state="heat", attributes={**home.states[AC].attributes, "hvac_action": "heating"})
    home.coordinator._ac_running_since[AC] = time.monotonic() - 400  # Running steadily for minutes
    await home.cycle()
    started = {eid for eid in (OTHER, CAMERA_AC) if home.started(eid)}
    assert len(started) == 1
    area = STUDIO if started == {OTHER} else CAMERA
    assert set(home.coordinator._start_power._open) == {f"{area}:join"}


def _saving(home):
    async def update(area_id, changes):
        home.rooms[area_id].update(changes)

    home.store.async_update_room = AsyncMock(side_effect=update)


def _warm(home):
    for sensor in (TEMP_LIVING, "sensor.studio_temp", CAMERA_TEMP):
        home.states[sensor] = SimpleNamespace(state="25.0", attributes={"unit_of_measurement": "°C"})


@pytest.mark.asyncio
async def test_a_start_between_cycles_is_reserved_at_its_command(hass, mock_config_entry):
    """A manual start whose grant ended with a cycle is asked for again and keeps its watts."""
    home = ThreeRooms(hass, mock_config_entry, cap=0)
    _warm(home)
    await home.cycle()  # Nothing starts; no grant is left
    budget = home.coordinator._power_budget_manager
    assert await async_climate_call(hass, "set_hvac_mode", {"entity_id": CAMERA_AC, "hvac_mode": "heat"})
    assert budget.status().reserved_watts == 500
    # The next start waits for the meter to show this one
    assert not await async_climate_call(hass, "set_hvac_mode", {"entity_id": OTHER, "hvac_mode": "heat"})


@pytest.mark.asyncio
async def test_a_start_is_refused_when_the_watts_fell_since_its_check(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry, cap=0)
    _warm(home)
    home.meter(3100)  # Only 200 W left of 3300
    await home.cycle()
    assert not await async_climate_call(hass, "set_hvac_mode", {"entity_id": CAMERA_AC, "hvac_mode": "heat"})
    assert home.coordinator._power_budget_manager.denial(CAMERA) == "insufficient_power"


@pytest.mark.asyncio
async def test_a_manual_start_refused_at_its_command_is_not_saved(hass, mock_config_entry):
    """Two rooms passed the check together; the second command finds the group full."""
    from homeassistant.components.climate import HVACMode

    home = ThreeRooms(hass, mock_config_entry, cap=1, power_budget_enabled=False)
    _warm(home)
    _saving(home)
    await home.cycle()
    entity = home.entity(CAMERA)
    with patch.object(entity, "_manual_activation_guard"):  # Passed while the group was empty
        home.coordinator._compressor_manager.dispatch(AC, AREA)  # Another room's start went out meanwhile
        with pytest.raises(ValueError, match="not admitted"):
            await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert home.rooms[CAMERA].get("room_hvac_mode") != "heat"
    assert not home.started(CAMERA_AC)
    assert home.coordinator._compressor_manager.activation_block_reason(CAMERA_AC) == "max_active"


@pytest.mark.asyncio
async def test_a_manual_off_keeps_the_slot_until_the_head_shows_off(hass, mock_config_entry):
    from homeassistant.components.climate import HVACMode

    home = ThreeRooms(hass, mock_config_entry, cap=1, power_budget_enabled=False)
    home.obey = False
    home.states[CAMERA_AC].state = "heat"
    _saving(home)
    await home.cycle()
    await home.entity(CAMERA).async_set_hvac_mode(HVACMode.OFF)  # Cloud lag: it still shows heat
    assert home.coordinator._compressor_manager.activation_block_reason(AC) == "max_active"
    home.states[CAMERA_AC].state = "off"
    _warm(home)
    await home.cycle()
    assert home.coordinator._compressor_manager.activation_block_reason(AC) != "max_active"


@pytest.mark.asyncio
async def test_a_running_member_in_no_room_holds_its_slot(hass, mock_config_entry):
    """After a restart: a group member no RoomMind room has is running."""
    home = ThreeRooms(hass, mock_config_entry, cap=1)
    del home.rooms[CAMERA]
    home.states[CAMERA_AC].state = "heat"
    data = await home.cycle()
    assert home.running() == {CAMERA_AC}
    assert {data["rooms"][area]["compressor_protection_reason"] for area in (AREA, STUDIO)} == {"max_active"}


@pytest.mark.asyncio
async def test_a_peer_seen_stopped_spoils_the_join_that_closes_in_the_same_cycle(hass, mock_config_entry):
    import time

    home = ThreeRooms(hass, mock_config_entry, cap=0)
    learner = home.coordinator._start_power
    learner.started(STUDIO, 1000.0, time.monotonic() - 400, alone=False, join_peers=frozenset({AC}))
    learner._open[f"{STUDIO}:join"][2] = 1700.0  # A peak was seen
    home.states[AC].state = "off"  # The peer stopped; this cycle's reading closes the window
    _warm(home)
    await home.cycle()
    assert f"{STUDIO}:join" not in learner.get_state()


@pytest.mark.asyncio
async def test_a_start_is_checked_again_when_the_meter_rose_after_its_grant(hass, mock_config_entry):
    """The manual check granted it; before the command went out the house drew more."""
    home = ThreeRooms(hass, mock_config_entry, cap=0)
    _warm(home)
    await home.cycle()
    budget = home.coordinator._power_budget_manager
    assert budget.request_heat_pump(CAMERA, 500, False)
    budget._available = 200.0  # A refresh between the check and the command
    assert not await async_climate_call(hass, "set_hvac_mode", {"entity_id": CAMERA_AC, "hvac_mode": "heat"})
    assert budget.denial(CAMERA) == "insufficient_power"


@pytest.mark.asyncio
async def test_a_member_in_no_room_seen_off_frees_its_slot(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry, cap=1)
    del home.rooms[CAMERA]
    home.states[CAMERA_AC].state = "heat"
    _warm(home)
    await home.cycle()  # Seeded as running
    assert home.coordinator._compressor_manager.activation_block_reason(AC) == "max_active"
    home.states[CAMERA_AC].state = "off"
    group = home.coordinator._compressor_manager.get_state("g")
    for eid in group.member_started_at:
        group.member_started_at[eid] -= 600  # Past the state-lag window
    await home.cycle()
    assert home.coordinator._compressor_manager.activation_block_reason(AC) != "max_active"


def test_a_removed_room_forgets_its_radiator_cover(hass, mock_config_entry):
    from .test_power_wait_radiators import _home

    home = _home(hass, mock_config_entry)
    home.coordinator._power_wait_fallback[AREA] = {"since": 0.0, "choice": "auto", "wait_since": 1.0}
    with patch("homeassistant.helpers.entity_registry.async_get"):
        home.coordinator._forget_room(AREA)
    assert AREA not in home.coordinator._power_wait_fallback


@pytest.mark.asyncio
async def test_a_join_granted_earlier_pays_the_solo_price_once_its_peer_idles(hass, mock_config_entry):
    import time

    home = ThreeRooms(hass, mock_config_entry, cap=0)
    _warm(home)
    await home.cycle()
    coordinator, budget = home.coordinator, home.coordinator._power_budget_manager
    home.states[AC] = SimpleNamespace(state="heat", attributes={**home.states[AC].attributes, "hvac_action": "heating"})
    coordinator._ac_running_since[AC] = time.monotonic() - 400
    join = coordinator._ac_start_budget_w(CAMERA, "heating", 2000)
    budget._available = 1500.0
    assert join < 1500 and budget.request_heat_pump(CAMERA, join, False)
    home.states[AC] = SimpleNamespace(state="heat", attributes={**home.states[AC].attributes, "hvac_action": "idle"})
    home.rooms[CAMERA]["heat_pump_power_watts"] = 2000
    assert not await async_climate_call(hass, "set_hvac_mode", {"entity_id": CAMERA_AC, "hvac_mode": "heat"})
