"""Suspending single ACs: stopping, persistence, restart and release."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.roommind.climate import RoomMindClimate
from custom_components.roommind.control.mpc_controller import MPCController
from custom_components.roommind.utils.climate_commands import is_held

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock

AC = "climate.living_ac"
OTHER = "climate.bedroom_ac"
AREA = SAMPLE_ROOM["area_id"]
GROUP = {"id": "g", "name": "Outdoor", "members": [AC, OTHER], "min_run_minutes": 15, "min_off_minutes": 5}


class Home:
    """A coordinator whose fake ACs obey the commands they receive."""

    def __init__(self, hass, entry, *, settings=None, room=None, obey=True):
        self.states = {eid: self.ac("heat") for eid in (AC, OTHER)}
        self.obey = obey
        self.calls: list[tuple[str, str, dict]] = []
        self.room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [AC],
            "devices": [{"entity_id": AC, "type": "ac", "role": "auto"}],
            **(room or {}),
        }
        self.store = _make_store_mock({AREA: self.room}, settings)
        hass.data = {"roommind": {"store": self.store}}
        hass.states.get = MagicMock(side_effect=self.states.get)
        hass.services.async_call = AsyncMock(side_effect=self._call)
        self.hass = hass
        self.coordinator = _create_coordinator(hass, entry)
        self.coordinator.async_request_refresh = AsyncMock()
        self.coordinator._compressor_manager.load_groups([GROUP])

    @staticmethod
    def ac(state, **attrs):
        modes = ["off", "heat", "cool", "dry", "fan_only"]
        return SimpleNamespace(state=state, attributes={"hvac_modes": modes, **attrs})

    async def _call(self, domain, service, data, **kwargs):
        self.calls.append((domain, service, data))
        if self.obey and service == "set_hvac_mode":
            self.states[data["entity_id"]].state = data["hvac_mode"]

    async def suspend(self, **kwargs):
        options = {"min_duration": 0, "expires_in": 3600, "urgent": True, "allow_fallback": False, **kwargs}
        return await self.coordinator.async_suspend_device(AC, "ha", "load_shedding", **options)

    async def resume(self):
        return await self.coordinator.async_resume_device(AC, "ha", "load_shedding")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool", "dry", "fan_only"])
async def test_suspending_turns_off_only_that_device(hass, mock_config_entry, mode):
    home = Home(hass, mock_config_entry)
    home.states[AC].state = mode
    result = await home.suspend()
    assert home.calls == [("climate", "set_hvac_mode", {"entity_id": AC, "hvac_mode": "off"})]
    assert home.states[OTHER].state == "heat"
    assert (result["status"], result["stop_state"], result["persisted"]) == ("created", "confirmed", True)
    home.store.async_update_room.assert_not_called()
    [saved] = home.store.async_save_settings.await_args.args[0]["device_holds"]
    assert (saved["entity_id"], saved["source"], saved["reason"]) == (AC, "ha", "load_shedding")


@pytest.mark.asyncio
async def test_renewing_does_not_repeat_a_confirmed_stop(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    assert (await home.suspend())["status"] == "renewed"
    assert len(home.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_id", ["climate.living_room", "climate.unknown", "switch.ac"])
async def test_only_a_configured_ac_can_be_suspended(hass, mock_config_entry, entity_id):
    home = Home(
        hass, mock_config_entry, room={"devices": [{"entity_id": "climate.living_room", "type": "trv", "role": "auto"}]}
    )
    with pytest.raises(ServiceValidationError):
        await home.coordinator.async_suspend_device(
            entity_id, "ha", "x", min_duration=0, expires_in=3600, urgent=False, allow_fallback=False
        )
    assert not is_held(entity_id)


@pytest.mark.asyncio
async def test_an_ac_without_an_off_mode_is_rejected(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    home.states[AC].attributes["hvac_modes"] = ["heat", "cool"]
    with pytest.raises(ServiceValidationError):
        await home.suspend()
    assert not is_held(AC)


@pytest.mark.asyncio
async def test_only_urgent_overrides_the_compressor_minimum_run(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    home.coordinator._compressor_manager.update_member(AC, True)
    assert (await home.suspend(urgent=False))["stop_state"] == "waiting_min_run"
    assert home.calls == []
    assert is_held(AC)
    assert (await home.suspend(urgent=True))["stop_state"] == "confirmed"
    # The minimum off time still protects the next start.
    assert home.coordinator._compressor_manager.check_can_activate(OTHER) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["window_open", "force_off"])
async def test_an_open_window_or_forced_off_ends_the_minimum_run_wait(hass, mock_config_entry, reason):
    home = Home(hass, mock_config_entry)
    home.coordinator._compressor_manager.update_member(AC, True)
    await home.suspend(urgent=False)
    await home.coordinator._async_enforce_holds()
    assert home.calls == []
    home.coordinator.rooms = {AREA: {reason: True}}
    await home.coordinator._async_enforce_holds()
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_an_unresponsive_device_gets_a_limited_number_of_stops(hass, mock_config_entry):
    home = Home(hass, mock_config_entry, obey=False)
    with patch("custom_components.roommind.coordinator.time") as clock:
        clock.time.return_value = 1_800_000_000.0
        for step in range(8):
            clock.monotonic.return_value = 1000.0 + step * 30
            if step == 0:
                assert (await home.suspend())["stop_state"] == "pending"
            else:
                await home.coordinator._async_enforce_holds()
    assert len(home.calls) == 3
    assert home.coordinator._hold_stops[AC].state == "stop_failed"
    assert is_held(AC)


@pytest.mark.asyncio
async def test_a_service_error_keeps_the_hold(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    hass.services.async_call = AsyncMock(side_effect=RuntimeError("cloud down"))
    assert (await home.suspend())["stop_state"] == "pending"
    assert is_held(AC)


@pytest.mark.asyncio
async def test_a_hanging_stop_command_times_out(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)

    async def hang(*args, **kwargs):
        await asyncio.sleep(60)

    hass.services.async_call = hang
    with patch("custom_components.roommind.coordinator.HOLD_STOP_TIMEOUT_SECONDS", 0.01):
        result = await asyncio.wait_for(home.suspend(), 2)
    assert result["stop_state"] == "pending"
    assert is_held(AC)


@pytest.mark.asyncio
async def test_an_unavailable_device_is_stopped_when_it_returns(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    home.states[AC].state = "unavailable"
    assert (await home.suspend())["stop_state"] == "pending"
    assert home.calls == []
    home.states[AC].state = "heat"
    await home.coordinator._async_enforce_holds()
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_a_busy_room_lock_does_not_delay_the_stop(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    async with home.coordinator.async_manual_room_command(AREA):
        result = await asyncio.wait_for(home.suspend(), 1)
    assert result["stop_state"] == "confirmed"


@pytest.mark.asyncio
async def test_a_start_already_sent_is_followed_by_off(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    home.states[AC].state = "heat"  # the earlier start reaches the device late
    home.coordinator._hold_stops[AC].last_attempt -= 60
    await home.coordinator._async_enforce_holds()
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_a_failed_save_still_stops_the_device_and_reports_the_error(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    home.store.async_save_settings.side_effect = OSError("disk full")
    with pytest.raises(HomeAssistantError):
        await home.suspend()
    assert home.states[AC].state == "off"
    assert is_held(AC)


@pytest.mark.asyncio
async def test_a_failed_save_keeps_the_hold_on_release(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    home.store.async_save_settings.side_effect = OSError("disk full")
    with pytest.raises(HomeAssistantError):
        await home.resume()
    assert is_held(AC)
    # The store keeps its own copy: it must hold the restored state, not the release.
    assert len(home.store.async_save_settings.await_args.args[0]["device_holds"]) == 1


@pytest.mark.asyncio
async def test_releasing_never_sends_a_command(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    home.calls.clear()
    result = await home.resume()
    assert result["status"] == "released"
    assert result["holds"] == []
    assert home.calls == []
    assert not is_held(AC)
    home.coordinator.async_request_refresh.assert_awaited()
    assert (await home.resume())["status"] == "not_found"


@pytest.mark.asyncio
async def test_an_early_release_reports_when_it_will_happen(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend(min_duration=300)
    result = await home.resume()
    assert result["status"] == "pending"
    assert result["pending_until"] is not None
    assert is_held(AC)


def _saved(**changes):
    now = 1_800_000_000.0
    return {
        "entity_id": AC,
        "source": "ha",
        "reason": "load_shedding",
        "created_at": now,
        "renewed_at": now,
        "min_until": now,
        "expires_at": now + 3600,
        "urgent": True,
        "allow_fallback": False,
        "release_requested": False,
        "heat_source": "secondary",
        **changes,
    }


@pytest.mark.asyncio
async def test_restart_restores_the_hold_and_stops_the_device_first(hass, mock_config_entry):
    home = Home(hass, mock_config_entry, settings={"device_holds": [_saved()], "compressor_groups": [GROUP]})
    home.states[OTHER].state = "off"  # A member showing heat would hold its slot and keep the group running
    with patch("custom_components.roommind.coordinator.time.time", return_value=1_800_000_100.0):
        await home.coordinator._async_update_data()
    climate = [call for call in home.calls if call[0] == "climate" and call[2].get("entity_id") == AC]
    assert climate
    assert all(data.get("hvac_mode") == "off" and service == "set_hvac_mode" for _, service, data in climate)
    assert is_held(AC)
    # The last stop is unknown after a restart, so the whole group waits.
    assert home.coordinator._compressor_manager.check_can_activate(AC) is False


@pytest.mark.asyncio
async def test_an_expired_hold_blocks_the_first_cycles_after_a_restart(hass, mock_config_entry):
    home = Home(hass, mock_config_entry, settings={"device_holds": [_saved()], "compressor_groups": [GROUP]})
    with patch("custom_components.roommind.coordinator.time.time", return_value=1_800_090_000.0):
        with patch.object(home.coordinator, "_in_startup_grace_period", return_value=True):
            await home.coordinator._async_update_data()
            assert is_held(AC)
        with patch.object(home.coordinator, "_in_startup_grace_period", return_value=False):
            await home.coordinator._async_update_data()
    assert not is_held(AC)
    assert not [c for c in home.calls if c[2].get("entity_id") == AC and c[2].get("hvac_mode") not in (None, "off")]


@pytest.mark.asyncio
async def test_removed_devices_lose_their_holds(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    home.store.get_rooms.return_value = {AREA: {**home.room, "acs": [], "devices": []}}
    with patch.object(home.coordinator, "_in_startup_grace_period", return_value=False):
        await home.coordinator._async_expire_holds()
    assert not is_held(AC)
    assert home.store.async_save_settings.await_args.args[0]["device_holds"] == []


@pytest.mark.asyncio
async def test_the_controller_reports_a_blocked_command_as_not_sent(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    await home.suspend()
    home.calls.clear()
    home.states[AC].state = "heat"  # even a redundant command must not count as running
    controller = MPCController(hass, home.room, model_manager=MagicMock(), has_external_sensor=True)
    controller.commanded_on.add(AC)
    assert await controller._call("set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"}) is False
    assert AC not in controller.commanded_on
    assert home.calls == []


def _room_climate(home):
    """The room's climate entity over a store that keeps its changes."""

    async def update(area_id, changes):
        home.room.update(changes)
        return home.room

    home.store.get_room.side_effect = lambda area_id: home.room
    home.store.async_update_room = AsyncMock(side_effect=update)
    home.coordinator.data = {"rooms": {}}
    entity = RoomMindClimate(home.coordinator, AREA)
    entity.hass = home.hass
    return entity


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool", "dry", "fan_only"])
async def test_a_manual_mode_is_saved_but_does_not_start_a_held_device(hass, mock_config_entry, mode):
    settings = {"power_budget_enabled": True, "power_sensor": "sensor.missing"}  # would refuse a start
    home = Home(hass, mock_config_entry, settings=settings)
    entity = _room_climate(home)
    await home.suspend()
    home.calls.clear()
    await entity.async_set_hvac_mode(HVACMode(mode))
    assert home.room["room_hvac_mode"] == mode
    assert home.states[AC].state == "off"
    assert home.calls == []
    assert AC not in home.coordinator._compressor_manager._states["g"].active_members


@pytest.mark.asyncio
async def test_a_manual_setpoint_is_saved_but_not_sent_to_a_held_device(hass, mock_config_entry):
    home = Home(hass, mock_config_entry, room={"room_hvac_mode": "heat"})
    entity = _room_climate(home)
    await home.suspend()
    home.calls.clear()
    await entity.async_set_temperature(temperature=22.0)
    assert home.room["override_heat"] == 22.0
    assert home.calls == []


@pytest.mark.asyncio
async def test_switching_the_room_off_while_suspended_survives_the_release(hass, mock_config_entry):
    home = Home(hass, mock_config_entry)
    entity = _room_climate(home)
    await home.suspend()
    await entity.async_set_hvac_mode(HVACMode.OFF)
    home.calls.clear()
    await home.resume()
    assert home.room["room_hvac_mode"] == "off"
    assert home.states[AC].state == "off"
    assert home.calls == []


@pytest.mark.asyncio
async def test_suspending_and_releasing_changes_no_room_setting(hass, mock_config_entry):
    home = Home(hass, mock_config_entry, room={"override_heat": 22.5, "override_type": "custom"})
    _room_climate(home)
    before = {**home.room}
    await home.suspend()
    await home.resume()
    assert home.room == before
    home.store.async_update_room.assert_not_awaited()
