"""Physical humidity control runs independently of room thermal mode."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get


def setup_control(hass, entry, *, mode="heat", device_state="off", manual=False, settings=None):
    area = SAMPLE_ROOM["area_id"]
    room = {
        **SAMPLE_ROOM,
        "room_hvac_mode": mode,
        "humidity_comfort_enabled": True,
        "devices": [*SAMPLE_ROOM["devices"], {"entity_id": "climate.ac_unit", "type": "ac"}],
        "dehumidifier": {"entity_id": "switch.dryer", "mode": "manual" if manual else "auto", "min_off_minutes": 0},
    }
    store = _make_store_mock({area: room}, settings)
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(
            temp="18.0" if mode == "heat" else "27.0" if mode == "cool" else "24.0",
            humidity="80",
            outdoor_temp="24" if mode == "cool" else "10",
            extra={
                "switch.dryer": (device_state, {}),
                "climate.ac_unit": (
                    "off",
                    {"hvac_modes": ["off", "heat", "cool", "dry"], "min_temp": 16, "max_temp": 30},
                ),
            },
        )
    )
    hass.services.async_call = AsyncMock()
    return _create_coordinator(hass, entry), store, room


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,thermal", [("heat", "heating"), ("cool", "cooling"), ("off", "idle")])
async def test_dedicated_comfort_does_not_replace_thermal_mode(hass, mock_config_entry, mode, thermal):
    coordinator, _, room = setup_control(hass, mock_config_entry, mode=mode)
    result = await coordinator._async_update_data()
    live = result["rooms"][room["area_id"]]
    assert live["mode"] == thermal
    assert live["dehumidifier"]["assigned_entity_id"] == "switch.dryer"
    assert any(c.args[:2] == ("switch", "turn_on") for c in hass.services.async_call.call_args_list)
    assert not any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list)
    assert room["room_hvac_mode"] == mode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "manual,available,expects_dry", [(False, "off", False), (True, "off", False), (False, "unavailable", True)]
)
async def test_ac_fallback_only_for_physical_unavailability(hass, mock_config_entry, manual, available, expects_dry):
    coordinator, _, _ = setup_control(hass, mock_config_entry, mode="off", device_state=available, manual=manual)
    await coordinator._async_update_data()
    assert any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list) is expects_dry


@pytest.mark.asyncio
async def test_disabled_automation_sends_no_dehumidifier_commands(hass, mock_config_entry):
    coordinator, _, _ = setup_control(hass, mock_config_entry, settings={"climate_control_active": False})
    await coordinator._async_update_data()
    assert not any(c.args[0] in ("humidifier", "switch", "climate") for c in hass.services.async_call.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("humidity_comfort", [False, True])
async def test_running_manual_dehumidifier_is_not_claimed_or_stopped(hass, mock_config_entry, humidity_comfort):
    coordinator, _, room = setup_control(hass, mock_config_entry, mode="off", device_state="on")
    room["humidity_comfort_enabled"] = humidity_comfort
    result = await coordinator._async_update_data()
    status = result["rooms"][room["area_id"]]["dehumidifier"]
    assert status["devices"][0]["reason"] == "manual"
    assert status["assigned_entity_id"] is None
    assert not any(c.args[0] == "switch" for c in hass.services.async_call.call_args_list)
    assert not any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list)


@pytest.mark.asyncio
async def test_mold_prefers_dedicated_without_dry_temperature_or_runtime_limits(hass, mock_config_entry):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, _, room = setup_control(hass, mock_config_entry, settings=settings)
    result = await coordinator._async_update_data()
    live = result["rooms"][room["area_id"]]
    assert live["mold_prevention_strategy"] == "dehumidifier", {
        k: live.get(k)
        for k in (
            "current_temp",
            "current_humidity",
            "mold_risk_level",
            "mold_surface_rh",
            "mold_prevention_active",
            "dehumidifier",
        )
    }
    assert live["mode"] == "heating"
    assert live["dehumidifier"]["request"] == "mold"
    coordinator._mold_manager._prevention_started[room["area_id"]] -= 4 * 3600
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["mold_prevention_strategy"] == "dehumidifier"


@pytest.mark.asyncio
async def test_native_action_reported_without_claiming_switch_compressor_is_running(hass, mock_config_entry):
    coordinator, _, room = setup_control(hass, mock_config_entry)
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["humidity_action"] == "idle"


def _owned_saves(store):
    return [c.args[0] for c in store.async_save_settings.call_args_list if "dehumidifier_owned" in c.args[0]]


@pytest.mark.asyncio
async def test_ownership_is_saved_once_when_roommind_starts_the_unit(hass, mock_config_entry):
    coordinator, store, _ = setup_control(hass, mock_config_entry)
    await coordinator._async_update_data()
    assert _owned_saves(store) == [{"dehumidifier_owned": ["switch.dryer"]}]
    await coordinator._async_update_data()
    assert len(_owned_saves(store)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("owned,reason", [(["switch.dryer"], None), ([], "manual")])
async def test_running_unit_owned_before_a_restart_stays_roommind_controlled(hass, mock_config_entry, owned, reason):
    coordinator, store, room = setup_control(
        hass, mock_config_entry, mode="off", device_state="on", settings={"dehumidifier_owned": owned}
    )
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["dehumidifier"]["devices"][0]["reason"] == reason
    assert _owned_saves(store) == []  # unchanged ownership: nothing to write


@pytest.mark.asyncio
async def test_laundry_start_persists_and_runs_on_a_dry_room(hass, mock_config_entry):
    coordinator, store, _ = setup_control(hass, mock_config_entry, manual=True)
    await coordinator._async_update_data()
    coordinator.async_request_refresh = AsyncMock()
    result = await coordinator.async_start_laundry("switch.dryer", 90)
    assert result["until"] is not None
    saved = store.async_save_settings.call_args.args[0]["dehumidifier_laundry"]
    assert saved["switch.dryer"]["previous"] == {"on": False, "owned": False, "mode": None, "fan": None}
    hass.services.async_call.reset_mock()
    await coordinator._async_update_data()
    assert any(c.args[:2] == ("switch", "turn_on") for c in hass.services.async_call.call_args_list)
    assert (await coordinator.async_stop_laundry("switch.dryer"))["stopped"] is True
    assert store.async_save_settings.call_args.args[0]["dehumidifier_laundry"] == {}


@pytest.mark.asyncio
async def test_laundry_on_unknown_device_is_refused(hass, mock_config_entry):
    from homeassistant.exceptions import ServiceValidationError

    coordinator, _, _ = setup_control(hass, mock_config_entry)
    await coordinator._async_update_data()
    with pytest.raises(ServiceValidationError):
        await coordinator.async_start_laundry("switch.other", 60)


@pytest.mark.asyncio
async def test_night_mold_run_survives_a_reload_and_keeps_its_minimum_run(hass, mock_config_entry, monkeypatch):
    """Integrated sequence of the 00:52 case: start, ON seen 30 s later, wall dips, reload, stop at 65 %."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room.update(night_mode_enabled=True, night_start="00:00", night_end="23:59", humidity_comfort_enabled=False)
    area = room["area_id"]

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    def services():
        names = [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"]
        hass.services.async_call.reset_mock()
        return names

    async def cycle(surface, seconds, *, level="ok"):
        clock[0] += seconds
        with patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=(level, surface)
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]

    unit("off")
    status = await cycle(70.0, 0, level="warning")
    assert services() == ["turn_on"] and status["request"] == "mold"
    unit("on")
    status = await cycle(70.0, 30, level="warning")  # the ON is seen 30 s later
    assert services() == [] and status["devices"][0]["mold_night"]
    status = await cycle(64.0, 150)  # 00:55: the wall dips, the minimum run holds
    assert services() == [] and status["devices"][0]["requesting_rooms"] == [area]
    saved = _owned_saves(store)[-1]["dehumidifier_owned"]
    assert saved[0]["mold_rooms"] == [area]

    # Reload: a new coordinator with what was persisted, the unit still running.
    store.get_settings.return_value = {**store.get_settings.return_value, "dehumidifier_owned": saved}
    coordinator = _create_coordinator(hass, mock_config_entry)
    status = await cycle(68.0, 60)
    assert services() == [] and status["devices"][0]["requesting_rooms"] == [area]
    assert status["devices"][0]["start_reason"] == "mold"
    status = await cycle(66.0, 20 * 60)  # minimum run over, wall still above 65 %
    assert services() == []
    status = await cycle(65.0, 60)
    assert services() == ["turn_off"] and status["devices"][0]["stop_reason"] == "night"


@pytest.mark.asyncio
async def test_overload_sheds_the_only_running_mold_dehumidifier_within_its_minimum(
    hass, mock_config_entry, monkeypatch
):
    """Only the dehumidifier runs (mold cycle): a confirmed overload stops it at once, no restart in hold/min_off."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room["humidity_comfort_enabled"] = False
    area = room["area_id"]
    overload = [False]
    monkeypatch.setattr(coordinator._power_budget_manager, "overload_confirmed", lambda: overload[0])

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    def services():
        names = [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"]
        hass.services.async_call.reset_mock()
        return names

    async def cycle(seconds):
        clock[0] += seconds
        with (
            patch(
                "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 72.0)
            ),
            patch("custom_components.roommind.coordinator.async_send_mold_notification", AsyncMock()),
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]["devices"][0]

    unit("off")
    await cycle(0)
    assert services() == ["turn_on"]
    unit("on")
    room["dehumidifier"]["min_off_minutes"] = 5
    await cycle(30)
    store.get_settings.return_value = {
        **store.get_settings.return_value,
        "power_budget_enabled": True,
        "power_budget_max_watts": 3000,
    }
    room["dehumidifier"]["power_watts"] = 300
    overload[0] = True
    device = await cycle(60)  # 90 s into a 20 min mold run
    assert services() == ["turn_off"] and device["stop_reason"] == "power_shed"
    overload[0] = False
    unit("off")
    device = await cycle(30)
    assert services() == [] and device["reason"] == "power_shed"
    device = await cycle(280)  # hold over, min_off from the OFF seen 280 s ago
    assert services() == [] and device["reason"] == "min_off"


@pytest.mark.asyncio
async def test_overload_sheds_a_unit_ha_reports_on_before_the_coordinator_saw_it(hass, mock_config_entry, monkeypatch):
    """Only automatic load; HA reports it ON 30 s after the start, the overload is confirmed in that same cycle."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room["humidity_comfort_enabled"] = False
    area = room["area_id"]
    overload = [False]
    monkeypatch.setattr(coordinator._power_budget_manager, "overload_confirmed", lambda: overload[0])

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    async def cycle(seconds):
        clock[0] += seconds
        with (
            patch(
                "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 72.0)
            ),
            patch("custom_components.roommind.coordinator.async_send_mold_notification", AsyncMock()),
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]["devices"][0]

    unit("off")
    await cycle(0)
    assert [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"] == ["turn_on"]
    hass.services.async_call.reset_mock()
    unit("on")
    store.get_settings.return_value = {**store.get_settings.return_value, "power_budget_enabled": True}
    overload[0] = True
    device = await cycle(30)
    assert [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"] == ["turn_off"]
    assert device["stop_reason"] == "power_shed"
