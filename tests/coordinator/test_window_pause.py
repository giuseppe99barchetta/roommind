"""Tests for window sensor delays, window open/close state transitions."""

from __future__ import annotations

import time
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.core import CoreState

from custom_components.roommind.const import MAX_SENSOR_STALENESS, MODE_IDLE

from .conftest import (
    SAMPLE_ROOM,
    _create_coordinator,
    _make_store_mock,
    make_mock_states_get,
)


class TestRoomMindCoordinator:
    """Tests for RoomMindCoordinator."""

    @pytest.mark.asyncio
    async def test_window_open_notification_is_opt_in(self, hass, mock_config_entry):
        """A zero threshold keeps window notifications disabled."""
        coordinator = _create_coordinator(hass, mock_config_entry)
        with patch(
            "custom_components.roommind.coordinator.async_send_mold_notification", new_callable=AsyncMock
        ) as send:
            await coordinator._notify_window_open(
                "living_room_abc12345",
                True,
                30,
                -0.5,
                {"window_open_notification_minutes": 0},
            )

        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_window_open_notification_uses_configured_threshold(self, hass, mock_config_entry):
        """An open window alerts once after its configured duration."""
        coordinator = _create_coordinator(hass, mock_config_entry)
        settings = {
            "window_open_notification_minutes": 15,
            "mold_notifications_enabled": True,
            "mold_notification_targets": [{"entity_id": "notify.phone"}],
        }
        with (
            patch("custom_components.roommind.coordinator._get_area_name", return_value="Living room"),
            patch(
                "custom_components.roommind.coordinator.async_send_mold_notification", new_callable=AsyncMock
            ) as send,
            patch("custom_components.roommind.coordinator.dismiss_mold_notification") as dismiss,
        ):
            await coordinator._notify_window_open("living_room_abc12345", True, 14, -0.5, settings)
            send.assert_not_awaited()

            await coordinator._notify_window_open("living_room_abc12345", True, 15, -0.5, settings)
            send.assert_awaited_once()
            assert "15 minutes" in send.await_args.kwargs["message"]

            await coordinator._notify_window_open("living_room_abc12345", False, None, None, settings)
            dismiss.assert_called_once_with(hass, "living_room_abc12345", "window_open")

    @pytest.mark.asyncio
    async def test_window_open_overrides_to_idle(self, hass, mock_config_entry):
        """Test that an open window sensor forces mode to idle and turns off devices."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "room_hvac_mode": "fan_only",
            "keep_fan_only_on_window_open": True,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        assert room_state["window_open"] is True

        # MODE_IDLE turns off all devices via set_hvac_mode "off"
        calls = hass.services.async_call.call_args_list
        hvac_off_calls = [
            c
            for c in calls
            if c
            == call(
                "climate",
                "set_hvac_mode",
                {"entity_id": "climate.living_room", "hvac_mode": "off"},
                blocking=True,
                context=ANY,
            )
        ]
        assert len(hvac_off_calls) >= 1

    @pytest.mark.asyncio
    async def test_window_open_preserves_ac_fan_only(self, hass, mock_config_entry):
        """An open window must not turn off an AC already in fan-only mode."""
        ac_entity = "climate.living_room_ac"
        room_with_window = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac_entity],
            "devices": [{"entity_id": ac_entity, "type": "ac", "role": "auto", "heating_system_type": ""}],
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
                extra={
                    ac_entity: (
                        "fan_only",
                        {"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16.0, "max_temp": 30.0},
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        assert room_state["window_open"] is True

        calls = hass.services.async_call.call_args_list
        assert (
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": ac_entity, "hvac_mode": "off"},
                blocking=True,
                context=ANY,
            )
            not in calls
        )

    @pytest.mark.asyncio
    async def test_persisted_fan_only_does_not_power_on_ac_at_startup(self, hass, mock_config_entry):
        """Persisted fan_only intent must never power on an AC that is physically off."""
        ac_entity = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac_entity],
            "devices": [{"entity_id": ac_entity, "type": "ac", "role": "auto", "heating_system_type": ""}],
            "room_hvac_mode": "fan_only",
            "keep_fan_only_on_window_open": True,
            "window_sensors": [],
        }
        store = _make_store_mock({"living_room_abc12345": room})
        hass.data = {"roommind": {"store": store}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                extra={
                    ac_entity: (
                        "off",
                        {"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16.0, "max_temp": 30.0},
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        await coordinator._async_update_data()

        calls = hass.services.async_call.call_args_list
        assert (
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": ac_entity, "hvac_mode": "off"},
                blocking=True,
                context=ANY,
            )
            not in calls
        )
        assert (
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": ac_entity, "hvac_mode": "fan_only"},
                blocking=True,
                context=ANY,
            )
            not in calls
        )

    @pytest.mark.asyncio
    async def test_persisted_fan_only_already_active_is_not_reasserted(self, hass, mock_config_entry):
        """Startup must not resend FAN_ONLY when the AC already reports fan_only."""
        ac_entity = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac_entity],
            "devices": [{"entity_id": ac_entity, "type": "ac", "role": "auto", "heating_system_type": ""}],
            "room_hvac_mode": "fan_only",
            "keep_fan_only_on_window_open": True,
            "window_sensors": [],
        }
        store = _make_store_mock({"living_room_abc12345": room})
        hass.data = {"roommind": {"store": store}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                extra={
                    ac_entity: (
                        "fan_only",
                        {"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16.0, "max_temp": 30.0},
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        await coordinator._async_update_data()

        hvac_calls = [
            c
            for c in hass.services.async_call.call_args_list
            if len(c.args) >= 2 and c.args[:2] == ("climate", "set_hvac_mode")
        ]
        assert not any(c.args[2].get("entity_id") == ac_entity for c in hvac_calls)

    @pytest.mark.asyncio
    async def test_physical_fan_only_is_preserved_during_normal_idle(self, hass, mock_config_entry):
        """Thermal idle must not turn off a physical fan_only state that reflects manual user intent."""
        ac_entity = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac_entity],
            "devices": [{"entity_id": ac_entity, "type": "ac", "role": "auto", "heating_system_type": ""}],
            "room_hvac_mode": "heat_cool",
            "logical_heat_target": 20.0,
            "logical_cool_target": 26.0,
            "window_sensors": [],
        }
        store = _make_store_mock({"living_room_abc12345": room})
        hass.data = {"roommind": {"store": store}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="23.0",
                extra={
                    ac_entity: (
                        "fan_only",
                        {
                            "hvac_modes": ["off", "cool", "fan_only"],
                            "hvac_action": "fan",
                            "current_temperature": 23.0,
                            "min_temp": 16.0,
                            "max_temp": 30.0,
                        },
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        await coordinator._async_update_data()

        calls = hass.services.async_call.call_args_list
        assert (
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": ac_entity, "hvac_mode": "off"},
                blocking=True,
                context=ANY,
            )
            not in calls
        )

    @pytest.mark.asyncio
    async def test_physical_fan_only_is_preserved_with_stale_trv_classification(self, hass, mock_config_entry):
        """Manual fan_only must survive idle even if the AC was classified as a TRV."""
        ac_entity = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [ac_entity],
            "acs": [],
            # An AC that was added while it reported incomplete capabilities
            # can have this stale classification in stored room data.
            "devices": [{"entity_id": ac_entity, "type": "trv", "role": "auto", "heating_system_type": ""}],
            "room_hvac_mode": "heat_cool",
            "logical_heat_target": 20.0,
            "logical_cool_target": 26.0,
            "window_sensors": [],
        }
        store = _make_store_mock({"living_room_abc12345": room})
        hass.data = {"roommind": {"store": store}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="23.0",
                extra={
                    ac_entity: (
                        "fan_only",
                        {
                            "hvac_modes": ["off", "cool", "fan_only"],
                            "hvac_action": "fan",
                            "current_temperature": 23.0,
                            "min_temp": 16.0,
                            "max_temp": 30.0,
                        },
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        await coordinator._async_update_data()

        assert (
            call(
                "climate",
                "set_hvac_mode",
                {"entity_id": ac_entity, "hvac_mode": "off"},
                blocking=True,
                context=ANY,
            )
            not in hass.services.async_call.call_args_list
        )

    @pytest.mark.asyncio
    async def test_window_closed_normal_operation(self, hass, mock_config_entry):
        """Test that a closed window sensor allows normal heating operation."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "off"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "heating"
        assert room_state["window_open"] is False

    @pytest.mark.asyncio
    async def test_window_sensor_unavailable_after_grace_treated_as_closed(self, hass, mock_config_entry):
        """A sensor that stays unavailable past the grace period counts as closed again."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "unavailable"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        with patch("custom_components.roommind.managers.window_manager.time") as mock_time:
            mock_time.time.return_value = 1000.0
            await coordinator._async_update_data()
            mock_time.time.return_value = 1000.0 + MAX_SENSOR_STALENESS + 1
            data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["window_open"] is False
        assert room_state["mode"] == "heating"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["unavailable", "unknown", None])
    async def test_window_sensor_unavailable_at_startup_holds_commands(self, hass, mock_config_entry, state):
        """Right after startup an unavailable sensor must not count as closed: no device commands."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 60,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        base = make_mock_states_get(window_sensors={"binary_sensor.living_room_window": state or "on"})

        def _states(entity_id):
            if entity_id == "binary_sensor.living_room_window" and state is None:
                return None
            return base(entity_id)

        hass.states.get = MagicMock(side_effect=_states)
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        climate_calls = [c for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]
        assert climate_calls == []

    @pytest.mark.asyncio
    async def test_window_open_right_after_unavailable_skips_open_delay(self, hass, mock_config_entry):
        """The unavailable cycle must not consume the first observation: open pauses at once despite open_delay."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 60,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
        )
        await coordinator._async_update_data()
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "on"})
        )
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["window_open"] is True
        assert room_state["mode"] == "idle"

    @pytest.mark.asyncio
    async def test_window_sensor_unavailable_keeps_open_state(self, hass, mock_config_entry):
        """A sensor that drops out while the window is open keeps the pause."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "on"})
        )
        await coordinator._async_update_data()
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
        )
        data = await coordinator._async_update_data()

        assert data["rooms"]["living_room_abc12345"]["window_open"] is True

    @staticmethod
    def _climate_calls(hass):
        return [c for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]

    @staticmethod
    async def _tick_with_stateless_sensor(request, hass, mock_config_entry, core_state, registered):
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 60,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}
        hass.state = core_state
        hass.services.async_call = AsyncMock()
        hass.states.get = MagicMock(side_effect=make_mock_states_get())
        registry = MagicMock()
        registry.async_get = MagicMock(return_value=MagicMock() if registered else None)

        coordinator = _create_coordinator(hass, mock_config_entry)
        patcher = patch("homeassistant.helpers.entity_registry.async_get", return_value=registry)
        patcher.start()
        request.addfinalizer(patcher.stop)
        data = await coordinator._async_update_data()
        return data["rooms"]["living_room_abc12345"], coordinator

    @pytest.mark.asyncio
    async def test_unregistered_window_sensor_without_state_waits_for_the_cap(self, request, hass, mock_config_entry):
        """No state and no registry entry is not proof of deletion (YAML entities have none):
        it waits out the grace period like an unavailable sensor, then counts as closed."""
        room_state, coordinator = await self._tick_with_stateless_sensor(
            request, hass, mock_config_entry, CoreState.running, registered=False
        )
        assert room_state["mode"] == "idle"
        assert coordinator._window_manager.is_pending("living_room_abc12345") is True
        assert self._climate_calls(hass) == []
        with patch("custom_components.roommind.managers.window_manager.time") as mock_time:
            mock_time.time.return_value = time.time() + MAX_SENSOR_STALENESS + 1
            data = await coordinator._async_update_data()
        assert coordinator._window_manager.is_pending("living_room_abc12345") is False
        assert data["rooms"]["living_room_abc12345"]["window_open"] is False

    @pytest.mark.asyncio
    async def test_missing_window_sensor_while_ha_starts_stays_pending(self, request, hass, mock_config_entry):
        """Entities may still be loading while HA starts: keep the pending behaviour."""
        room_state, coordinator = await self._tick_with_stateless_sensor(
            request, hass, mock_config_entry, CoreState.starting, registered=False
        )
        assert room_state["mode"] == "idle"
        assert coordinator._window_manager.is_pending("living_room_abc12345") is True
        assert self._climate_calls(hass) == []

    @pytest.mark.asyncio
    async def test_registered_window_sensor_without_state_stays_pending(self, request, hass, mock_config_entry):
        """The entity exists (registry entry), only its state is missing: wait for the staleness cap."""
        room_state, coordinator = await self._tick_with_stateless_sensor(
            request, hass, mock_config_entry, CoreState.running, registered=True
        )
        assert room_state["mode"] == "idle"
        assert coordinator._window_manager.is_pending("living_room_abc12345") is True
        assert self._climate_calls(hass) == []

    @pytest.mark.asyncio
    async def test_registered_window_sensor_without_state_expires_after_cap(self, request, hass, mock_config_entry):
        room_state, coordinator = await self._tick_with_stateless_sensor(
            request, hass, mock_config_entry, CoreState.running, registered=True
        )
        with patch("custom_components.roommind.managers.window_manager.time") as mock_time:
            mock_time.time.return_value = time.time() + MAX_SENSOR_STALENESS + 1
            data = await coordinator._async_update_data()
        assert coordinator._window_manager.is_pending("living_room_abc12345") is False
        assert data["rooms"]["living_room_abc12345"]["window_open"] is False

    @pytest.mark.asyncio
    async def test_window_pending_skips_ekf_training(self, hass, mock_config_entry):
        """While the window state is unresolved, EKF training is skipped (flushed), not run as idle."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}
        hass.services.async_call = AsyncMock()
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
        )

        coordinator = _create_coordinator(hass, mock_config_entry)
        with patch.object(coordinator._ekf_training, "process") as process:
            await coordinator._async_update_data()

        assert process.call_args_list
        for c in process.call_args_list:
            assert c.kwargs["raw_open"] is True
            assert c.kwargs["window_open"] is False

    @pytest.mark.asyncio
    async def test_no_window_sensors_normal_operation(self, hass, mock_config_entry):
        """Test that an empty window_sensors list results in normal heating."""
        room_with_no_windows = {
            **SAMPLE_ROOM,
            "window_sensors": [],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_no_windows})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(side_effect=make_mock_states_get())
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["window_open"] is False
        assert room_state["mode"] == "heating"

    @pytest.mark.asyncio
    async def test_multiple_windows_one_open_pauses(self, hass, mock_config_entry):
        """Test that if any one of multiple window sensors is open, mode is idle."""
        room_with_windows = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.window1", "binary_sensor.window2"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_windows})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={
                    "binary_sensor.window1": "off",
                    "binary_sensor.window2": "on",
                },
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["window_open"] is True
        assert room_state["mode"] == "idle"

    @pytest.mark.asyncio
    async def test_window_open_delay_not_reached(self, hass, mock_config_entry):
        """Test that window open does NOT pause until open_delay is reached."""
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 120,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Mark room as already known (simulates prior cycle with window closed)
        coordinator._window_manager._seen.add("living_room_abc12345")
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "heating"
        assert room_state["window_open"] is False

    @pytest.mark.asyncio
    async def test_window_open_delay_reached(self, hass, mock_config_entry):
        """Test that window open pauses climate once open_delay has elapsed."""
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 120,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Pre-set: window has been open for 130s (exceeds 120s delay)
        coordinator._window_manager._seen.add("living_room_abc12345")
        coordinator._window_manager._open_since["living_room_abc12345"] = time.time() - 130
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        assert room_state["window_open"] is True

    @pytest.mark.asyncio
    async def test_window_close_delay_not_reached(self, hass, mock_config_entry):
        """Test that climate stays paused until close_delay has elapsed."""
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_close_delay": 300,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "off"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Pre-set: room was paused (window was open), now window is closed but delay not met
        coordinator._window_manager._paused["living_room_abc12345"] = True
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        assert room_state["window_open"] is True

    @pytest.mark.asyncio
    async def test_window_close_delay_reached(self, hass, mock_config_entry):
        """Test that climate resumes once close_delay has elapsed after window closed."""
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_close_delay": 300,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "off"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Pre-set: room was paused and window has been closed for 310s (exceeds 300s delay)
        coordinator._window_manager._paused["living_room_abc12345"] = True
        coordinator._window_manager._closed_since["living_room_abc12345"] = time.time() - 310
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "heating"
        assert room_state["window_open"] is False

    @pytest.mark.asyncio
    async def test_window_open_delay_tracks_temperature(self, hass, mock_config_entry):
        """During open_delay, EKF parameters must not be trained but temperature
        state (_x[0]) must be tracked via update_window_open().

        Without temperature tracking, when the window closes before open_delay
        elapses, the stale _x[0] causes a massive innovation on the first normal
        EKF update, corrupting alpha/tau.
        """
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 120,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Mark room as already known (simulates prior cycle with window closed)
        coordinator._window_manager._seen.add("living_room_abc12345")

        with patch.object(
            coordinator._model_manager,
            "update_window_open",
            wraps=coordinator._model_manager.update_window_open,
        ) as mock_win_update:
            data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        # Still heating (delay not reached)
        assert room_state["mode"] == "heating"
        assert room_state["window_open"] is False

        # EKF accumulator must be cleared (not carried over into next cycle)
        assert "living_room_abc12345" not in coordinator._ekf_training._accumulated_dt
        assert "living_room_abc12345" not in coordinator._ekf_training._accumulated_mode
        assert "living_room_abc12345" not in coordinator._ekf_training._accumulated_pf

        # update_window_open must be called to track temperature state,
        # but k_window must NOT learn during delay (heating still active)
        mock_win_update.assert_called_once()
        _, kwargs = mock_win_update.call_args
        assert kwargs.get("learn_k_window") is False

    @pytest.mark.asyncio
    async def test_window_open_skips_k_window_with_residual_heat(self, hass, mock_config_entry):
        """k_window must not be learned when residual heat is still present.

        With underfloor heating the floor continues releasing heat after the
        system stops.  Learning k_window in this state would underestimate
        the window cooling rate because the residual heat masks it.
        """
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "heating_system_type": "underfloor",
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Simulate residual heat: heating was active, then stopped recently.
        # _on_since before _off_since gives a non-zero heat duration, and
        # a recent _off_since means the exponential decay hasn't elapsed.
        coordinator._residual_tracker._on_since["living_room_abc12345"] = time.time() - 120
        coordinator._residual_tracker._off_since["living_room_abc12345"] = time.time() - 5
        coordinator._residual_tracker._off_power["living_room_abc12345"] = 1.0
        # Also set previous_mode so get_q_residual returns > 0
        coordinator._previous_modes["living_room_abc12345"] = MODE_IDLE

        with patch.object(
            coordinator._model_manager,
            "update_window_open",
            wraps=coordinator._model_manager.update_window_open,
        ) as mock_win_update:
            await coordinator._async_update_data()

        # update_window_open must be called (temperature tracking) but
        # k_window must NOT be learned because q_residual > 0
        mock_win_update.assert_called_once()
        _, kwargs = mock_win_update.call_args
        assert kwargs.get("learn_k_window") is False

    @pytest.mark.asyncio
    async def test_window_open_learns_k_window_without_residual_heat(self, hass, mock_config_entry):
        """k_window IS learned when window is open and no residual heat remains."""
        room_with_window = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
        }
        store = _make_store_mock({"living_room_abc12345": room_with_window})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)

        with patch.object(
            coordinator._model_manager,
            "update_window_open",
            wraps=coordinator._model_manager.update_window_open,
        ) as mock_win_update:
            await coordinator._async_update_data()
            await coordinator._async_update_data()

        # k_window should be learned (no residual heat, no delay); the first cycle after
        # start only takes over the temperature, the stored one may be hours old (#478)
        assert mock_win_update.call_count == 2
        assert mock_win_update.call_args_list[0].kwargs.get("learn_k_window") is False
        assert mock_win_update.call_args.kwargs.get("learn_k_window") is True

    @pytest.mark.asyncio
    async def test_zero_delays_instant_behavior(self, hass, mock_config_entry):
        """Test that zero delays cause instant pause (backward compatible)."""
        room_zero_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 0,
            "window_close_delay": 0,
        }
        store = _make_store_mock({"living_room_abc12345": room_zero_delay})
        hass.data = {"roommind": {"store": store}}

        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.living_room_window": "on"},
            )
        )
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        data = await coordinator._async_update_data()

        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "idle"
        assert room_state["window_open"] is True

    @pytest.mark.asyncio
    async def test_window_briefly_opened_then_closed(self, hass, mock_config_entry):
        """Test that a brief window open (under delay) never pauses climate."""
        room_with_delay = {
            **SAMPLE_ROOM,
            "window_sensors": ["binary_sensor.living_room_window"],
            "window_open_delay": 120,
        }
        store = _make_store_mock({"living_room_abc12345": room_with_delay})
        hass.data = {"roommind": {"store": store}}

        # First call: window is open -- delay timer starts but not reached
        mock_states = {}
        base_mock = make_mock_states_get()

        def mock_states_get(entity_id):
            if entity_id in mock_states:
                return mock_states[entity_id]
            return base_mock(entity_id)

        hass.states.get = MagicMock(side_effect=mock_states_get)
        hass.services.async_call = AsyncMock()

        coordinator = _create_coordinator(hass, mock_config_entry)
        # Mark room as already known (simulates prior cycle with window closed)
        coordinator._window_manager._seen.add("living_room_abc12345")

        # Window opens
        window_state = MagicMock()
        window_state.state = "on"
        mock_states["binary_sensor.living_room_window"] = window_state
        data = await coordinator._async_update_data()
        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "heating"
        assert "living_room_abc12345" in coordinator._window_manager._open_since

        # Window closes before delay reached
        window_state.state = "off"
        data = await coordinator._async_update_data()
        room_state = data["rooms"]["living_room_abc12345"]
        assert room_state["mode"] == "heating"
        assert room_state["window_open"] is False
        assert "living_room_abc12345" not in coordinator._window_manager._open_since

    @pytest.mark.asyncio
    async def test_room_removed_cleans_up_window_state(self, hass, mock_config_entry):
        """Test that removing a room cleans up all window delay state dicts."""
        coordinator = _create_coordinator(hass, mock_config_entry)
        coordinator.async_request_refresh = AsyncMock()

        area_id = "living_room_abc12345"

        # Pre-populate window delay state
        coordinator._window_manager._open_since[area_id] = time.time() - 60
        coordinator._window_manager._closed_since[area_id] = time.time() - 30
        coordinator._window_manager._paused[area_id] = True

        mock_registry = MagicMock()
        mock_registry.entities = MagicMock()
        mock_registry.entities.values.return_value = []
        with patch(
            "homeassistant.helpers.entity_registry.async_get",
            return_value=mock_registry,
        ):
            await coordinator.async_room_removed(area_id)

        assert area_id not in coordinator._window_manager._open_since
        assert area_id not in coordinator._window_manager._closed_since
        assert area_id not in coordinator._window_manager._paused
        assert area_id not in coordinator._window_manager._seen

    @pytest.mark.asyncio
    async def test_window_open_setback_trv_is_not_kept_heating(self, hass, mock_config_entry):
        """idle_action=setback must not keep a TRV in heat while the window is open (A1)."""
        trv = "climate.living_room"
        room = {
            **SAMPLE_ROOM,
            "devices": [
                {"entity_id": trv, "type": "trv", "role": "auto", "heating_system_type": "", "idle_action": "setback"}
            ],
            "window_sensors": ["binary_sensor.w"],
        }
        hass.data = {"roommind": {"store": _make_store_mock({"living_room_abc12345": room})}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="17.0",
                window_sensors={"binary_sensor.w": "on"},
                extra={
                    trv: (
                        "heat",
                        {"hvac_modes": ["off", "heat"], "temperature": 30.0, "min_temp": 5.0, "max_temp": 30.0},
                    )
                },
            )
        )
        hass.services.async_call = AsyncMock()

        data = await _create_coordinator(hass, mock_config_entry)._async_update_data()

        assert data["rooms"]["living_room_abc12345"]["window_open"] is True
        climate_calls = [c.args[1:3] for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]
        assert ("set_hvac_mode", {"entity_id": trv, "hvac_mode": "off"}) in climate_calls
        # Only the min_temp parking setpoint of the OFF path, never the setback (target - 2).
        assert all(d["temperature"] == 5.0 for svc, d in climate_calls if svc == "set_temperature")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("physical", ["fan_only", "cool"])
    async def test_window_open_idle_fan_only_turns_off_when_keep_disabled(self, hass, mock_config_entry, physical):
        """idle_action=fan_only + keep_fan_only_on_window_open=False → OFF (A5)."""
        ac = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac],
            "devices": [
                {"entity_id": ac, "type": "ac", "role": "auto", "heating_system_type": "", "idle_action": "fan_only"}
            ],
            "window_sensors": ["binary_sensor.w"],
            "keep_fan_only_on_window_open": False,
        }
        hass.data = {"roommind": {"store": _make_store_mock({"living_room_abc12345": room})}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.w": "on"},
                extra={ac: (physical, {"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16.0, "max_temp": 30.0})},
            )
        )
        hass.services.async_call = AsyncMock()

        await _create_coordinator(hass, mock_config_entry)._async_update_data()

        climate_calls = [c.args[1:3] for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]
        assert ("set_hvac_mode", {"entity_id": ac, "hvac_mode": "off"}) in climate_calls
        assert ("set_hvac_mode", {"entity_id": ac, "hvac_mode": "fan_only"}) not in climate_calls

    @pytest.mark.asyncio
    async def test_window_open_manual_fan_only_kept_when_keep_enabled(self, hass, mock_config_entry):
        """Manual fan_only with keep_fan_only_on_window_open=True is left untouched."""
        ac = "climate.living_room_ac"
        room = {
            **SAMPLE_ROOM,
            "thermostats": [],
            "acs": [ac],
            "devices": [
                {"entity_id": ac, "type": "ac", "role": "auto", "heating_system_type": "", "idle_action": "fan_only"}
            ],
            "window_sensors": ["binary_sensor.w"],
            "keep_fan_only_on_window_open": True,
        }
        hass.data = {"roommind": {"store": _make_store_mock({"living_room_abc12345": room})}}
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                window_sensors={"binary_sensor.w": "on"},
                extra={
                    ac: ("fan_only", {"hvac_modes": ["off", "cool", "fan_only"], "min_temp": 16.0, "max_temp": 30.0})
                },
            )
        )
        hass.services.async_call = AsyncMock()

        await _create_coordinator(hass, mock_config_entry)._async_update_data()

        climate_calls = [c.args[1:3] for c in hass.services.async_call.call_args_list if c.args[0] == "climate"]
        assert ("set_hvac_mode", {"entity_id": ac, "hvac_mode": "off"}) not in climate_calls


@pytest.mark.asyncio
async def test_dehumidifier_window_view_keeps_an_open_window_that_drops_out(hass, mock_config_entry):
    """The raw view used by the dehumidifier and mold DRY follows the held state, not 'unavailable = closed'."""
    room = {**SAMPLE_ROOM, "window_sensors": ["binary_sensor.living_room_window"]}
    store = _make_store_mock({"living_room_abc12345": room})
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    coordinator = _create_coordinator(hass, mock_config_entry)

    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
    )
    # unresolved at startup: protections treat it as open
    assert coordinator._is_window_open(room) is True

    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "on"})
    )
    await coordinator._async_update_data()
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
    )
    assert coordinator._is_window_open(room) is True

    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "off"})
    )
    await coordinator._async_update_data()
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": "unavailable"})
    )
    assert coordinator._is_window_open(room) is False


def _window_room(hass, **extra):
    room = {**SAMPLE_ROOM, "window_sensors": ["binary_sensor.living_room_window"], **extra}
    hass.data = {"roommind": {"store": _make_store_mock({"living_room_abc12345": room})}}
    hass.services.async_call = AsyncMock()
    return room


def _window_state(hass, state, **kw):
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(window_sensors={"binary_sensor.living_room_window": state}, **kw)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "reason", "pending"), [("on", "window_open", False), ("unknown", "window_pending", True)]
)
async def test_window_block_names_its_reason(hass, mock_config_entry, state, reason, pending):
    """A window block reports why instead of the generic 'inactive'."""
    _window_room(hass)
    _window_state(hass, state)
    coordinator = _create_coordinator(hass, mock_config_entry)
    room = (await coordinator._async_update_data())["rooms"]["living_room_abc12345"]
    assert room["mode"] == "idle"
    assert room["heat_source_reason"] == reason
    assert room["window_pending"] is pending
    assert room["heat_source"] == "inactive"


@pytest.mark.asyncio
async def test_window_closed_keeps_the_ordinary_reason(hass, mock_config_entry):
    _window_room(hass)
    _window_state(hass, "off")
    coordinator = _create_coordinator(hass, mock_config_entry)
    room = (await coordinator._async_update_data())["rooms"]["living_room_abc12345"]
    assert room["heat_source_reason"] == "inactive"
    assert room["window_pending"] is False


@pytest.mark.asyncio
async def test_window_blocks_and_releases_cooling(hass, mock_config_entry):
    """Cooling goes through the same window gate as heating."""
    _window_room(
        hass,
        thermostats=[],
        acs=["climate.living_room"],
        devices=[{"entity_id": "climate.living_room", "type": "ac", "role": "auto", "heating_system_type": ""}],
        climate_mode="cool_only",
        window_close_delay=0,
    )
    ac = ("cool", {"current_temperature": 28.0, "temperature": 24.0, "hvac_modes": ["off", "cool"]})
    _window_state(hass, "on", temp="28.0", outdoor_temp="30.0", extra={"climate.living_room": ac})
    coordinator = _create_coordinator(hass, mock_config_entry)
    room = (await coordinator._async_update_data())["rooms"]["living_room_abc12345"]
    assert room["mode"] == "idle"
    assert room["window_open"] is True
    assert room["heat_source_reason"] == "window_open"

    _window_state(hass, "off", temp="28.0", outdoor_temp="30.0", extra={"climate.living_room": ac})
    room = (await coordinator._async_update_data())["rooms"]["living_room_abc12345"]
    assert room["window_open"] is False
    assert room["mode"] == "cooling"


@pytest.mark.asyncio
async def test_k_window_not_learned_during_close_countdown(hass, mock_config_entry):
    """Once every contact reads 'off', the close delay must not train the window-loss coefficient."""
    _window_room(hass, window_close_delay=600)
    _window_state(hass, "on")
    coordinator = _create_coordinator(hass, mock_config_entry)
    with patch.object(
        coordinator._model_manager, "update_window_open", wraps=coordinator._model_manager.update_window_open
    ) as win_update:
        await coordinator._async_update_data()
        await coordinator._async_update_data()
        assert win_update.call_args.kwargs["learn_k_window"] is True
        _window_state(hass, "off")
        await coordinator._async_update_data()
    assert coordinator._window_manager.is_paused("living_room_abc12345")
    assert win_update.call_args.kwargs["learn_k_window"] is False


@pytest.mark.asyncio
async def test_another_rooms_occupancy_sensor_is_classified_private(hass, mock_config_entry):
    """The per-cycle occupancy set covers every room, so a shared helper is private as a window too."""
    helper = "binary_sensor.living_room_window"
    room = {**SAMPLE_ROOM, "window_sensors": [helper]}
    other = {**SAMPLE_ROOM, "area_id": "bedroom_x", "occupancy_sensors": [helper]}
    store = _make_store_mock({"living_room_abc12345": room, "bedroom_x": other})
    hass.data = {"roommind": {"store": store}}
    hass.services.async_call = AsyncMock()
    _window_state(hass, "off")
    coordinator = _create_coordinator(hass, mock_config_entry)
    await coordinator._async_update_data()
    assert coordinator._window_manager._privacy["living_room_abc12345"][helper] is True
