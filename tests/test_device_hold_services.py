"""roommind.suspend_device and roommind.resume_device: input, permissions and what they expose."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
import yaml
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser

from custom_components.roommind import async_setup
from custom_components.roommind.binary_sensor import RoomMindEnergySuspendedSensor, async_setup_entry
from custom_components.roommind.device_hold_services import async_register_device_hold_services
from custom_components.roommind.repairs import async_sync_room_issues

ROOT = Path(__file__).parent.parent / "custom_components" / "roommind"
AC = "climate.ac"


@pytest.fixture
def services(hass):
    """The registered services as {name: (handler, schema, kwargs)}."""
    hass.data = {"roommind": {"coordinator": MagicMock()}}
    coordinator = hass.data["roommind"]["coordinator"]
    coordinator.async_suspend_device = AsyncMock(return_value={"status": "created"})
    coordinator.async_resume_device = AsyncMock(return_value={"status": "released"})
    async_register_device_hold_services(hass)
    return {
        call.args[1]: (call.args[2], call.kwargs["schema"], call.kwargs)
        for call in hass.services.async_register.call_args_list
    }


async def call(services, name, data, user_id=None):
    handler, schema, _ = services[name]
    return await handler(SimpleNamespace(data=schema(data), context=SimpleNamespace(user_id=user_id)))


@pytest.mark.asyncio
async def test_the_integration_registers_the_services(hass):
    hass.data = {}
    with patch("custom_components.roommind.async_register_websocket_commands"):
        assert await async_setup(hass, {})
    registered = {call.args[:2] for call in hass.services.async_register.call_args_list}
    assert registered == {
        ("roommind", "suspend_device"),
        ("roommind", "resume_device"),
        ("roommind", "set_heat_source"),
        ("roommind", "start_laundry"),
        ("roommind", "stop_laundry"),
    }


def test_both_services_can_return_a_response(services):
    assert set(services) == {"suspend_device", "resume_device"}
    assert all(kwargs["supports_response"] is SupportsResponse.OPTIONAL for _, _, kwargs in services.values())


@pytest.mark.asyncio
async def test_suspend_uses_safe_defaults(hass, services):
    assert await call(services, "suspend_device", {"entity_id": AC, "source": "home_assistant"}) == {
        "status": "created"
    }
    hass.data["roommind"]["coordinator"].async_suspend_device.assert_awaited_once_with(
        AC,
        "home_assistant",
        "load_shedding",
        min_duration=0.0,
        expires_in=3600.0,
        urgent=False,
        allow_fallback=False,
    )


@pytest.mark.asyncio
async def test_resume_names_exactly_one_hold(hass, services):
    await call(services, "resume_device", {"entity_id": AC, "source": "solar", "reason": "peak"})
    hass.data["roommind"]["coordinator"].async_resume_device.assert_awaited_once_with(AC, "solar", "peak")


@pytest.mark.parametrize(
    "bad",
    [
        {"entity_id": "switch.ac"},
        {"entity_id": [AC, "climate.other"]},
        {"source": ""},
        {"source": "Not A Slug"},
        {"source": "x" * 65},
        {"reason": "{{ now() }}"},
        {"expires_in": "00:04:59"},
        {"expires_in": "24:00:01"},
        {"min_duration": "-00:01:00"},
        {"unknown": 1},
    ],
)
def test_invalid_input_is_rejected(services, bad):
    with pytest.raises(vol.Invalid):
        services["suspend_device"][1]({"entity_id": AC, "source": "ha", **bad})


def test_durations_accept_the_ui_format(services):
    data = services["suspend_device"][1]({"entity_id": AC, "source": "ha", "expires_in": {"minutes": 30}})
    assert data["expires_in"] == timedelta(minutes=30)


@pytest.mark.asyncio
async def test_a_minimum_longer_than_the_deadline_is_rejected(hass, services):
    data = {"entity_id": AC, "source": "ha", "min_duration": "01:00:01", "expires_in": "01:00:00"}
    with pytest.raises(ServiceValidationError):
        await call(services, "suspend_device", data)
    hass.data["roommind"]["coordinator"].async_suspend_device.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["suspend_device", "resume_device"])
async def test_users_need_control_permission_for_the_device(hass, services, name):
    user = MagicMock()
    user.permissions.check_entity.return_value = False
    hass.auth.async_get_user = AsyncMock(return_value=user)
    data = {"entity_id": AC, "source": "ha"}
    with pytest.raises(Unauthorized):
        await call(services, name, data, user_id="someone")
    user.permissions.check_entity.return_value = True
    assert await call(services, name, data, user_id="someone")
    hass.auth.async_get_user.return_value = None
    with pytest.raises(UnknownUser):
        await call(services, name, data, user_id="gone")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["suspend_device", "resume_device"])
async def test_an_unloaded_integration_reports_an_error(hass, services, name):
    hass.data["roommind"].pop("coordinator")
    with pytest.raises(ServiceValidationError):
        await call(services, name, {"entity_id": AC, "source": "ha"})


def test_the_service_descriptions_match_the_schemas(services):
    described = yaml.safe_load((ROOT / "services.yaml").read_text(encoding="utf-8"))
    for language in ("strings.json", "translations/en.json", "translations/de.json", "translations/it.json"):
        texts = json.loads((ROOT / language).read_text(encoding="utf-8"))
        assert "energy_suspended" in texts["entity"]["binary_sensor"]
        assert {"title", "description"} <= set(texts["issues"]["device_hold_not_stopped"])
        for name, (_, schema, _) in services.items():
            fields = {str(key) for key in schema.schema}
            assert set(described[name]["fields"]) == fields
            assert set(texts["services"][name]["fields"]) == fields


def _sensor(hass, *, held=True, **live):
    coordinator = MagicMock()
    coordinator.hass = hass
    coordinator.data = {"available_power": 900.0, "rooms": {"room": live}}
    coordinator.room_hold_status.return_value = (
        {AC: {"stop_state": "confirmed", "holds": [{"source": "ha", "reason": "load_shedding"}]}} if held else {}
    )
    with patch("custom_components.roommind.binary_sensor._get_room_display_name", return_value="Room"):
        return RoomMindEnergySuspendedSensor(coordinator, "room")


def test_the_sensor_reports_the_hold_at_once(hass):
    sensor = _sensor(hass, requested_mode="heating", requested_power=80)
    assert sensor.is_on is True
    attributes = sensor.extra_state_attributes
    assert attributes["devices"][AC]["holds"][0]["reason"] == "load_shedding"
    assert (attributes["requested_mode"], attributes["requested_power"]) == ("heating", 80)
    assert attributes["available_power"] == 900.0
    assert attributes["blocked_by"] == ["energy_hold"]
    assert _sensor(hass, held=False).is_on is False


@pytest.mark.parametrize(
    ("live", "expected"),
    [
        ({"requested_mode": "idle", "window_open": True}, []),
        ({"requested_mode": "heating"}, []),
        ({"requested_mode": "heating", "window_open": True}, ["window"]),
        ({"requested_mode": "cooling", "power_budget_blocked": True}, ["power_budget"]),
        ({"requested_mode": "heating", "compressor_protection_reason": "min_off"}, ["compressor_min_off"]),
        ({"requested_mode": "heating", "compressor_protection_reason": "min_run"}, []),
        ({"requested_mode": "heating", "force_off": True}, ["forced_off"]),
    ],
)
def test_the_sensor_explains_why_a_released_room_does_not_start(hass, live, expected):
    assert _sensor(hass, held=False, **live).extra_state_attributes["blocked_by"] == expected


def test_changing_values_are_not_recorded():
    assert {"requested_power", "available_power"} <= RoomMindEnergySuspendedSensor._unrecorded_attributes


@pytest.mark.asyncio
async def test_only_indoor_rooms_with_an_ac_get_the_sensor(hass, mock_config_entry):
    ac = [{"entity_id": AC, "type": "ac"}]
    trv = [{"entity_id": "climate.trv", "type": "trv"}]
    rooms = {"a": {"devices": ac}, "b": {"devices": trv}, "c": {"devices": ac, "is_outdoor": True}}
    coordinator = MagicMock(_energy_hold_entity_areas=set())
    store = MagicMock()
    hass.data = {"roommind": {mock_config_entry.entry_id: coordinator, "store": store}}
    added = MagicMock()
    with (
        patch("custom_components.roommind.binary_sensor.rooms_with_area", return_value=rooms),
        patch("custom_components.roommind.binary_sensor._get_room_display_name", return_value="Room"),
    ):
        await async_setup_entry(hass, mock_config_entry, added)
    created = [e for e in added.call_args.args[0] if isinstance(e, RoomMindEnergySuspendedSensor)]
    assert [entity.unique_id for entity in created] == ["roommind_a_energy_suspended"]
    assert coordinator._energy_hold_entity_areas == {"a"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop_state", "reported"), [("stop_failed", True), ("confirmed", False), ("pending", False)])
async def test_only_a_device_that_will_not_stop_opens_a_repair(hass, stop_state, reported):
    hass.data = {"roommind": {}}
    rooms = {"room": {"anomalies": [], "energy_holds": {AC: {"stop_state": stop_state, "holds": []}}}}
    with patch("custom_components.roommind.repairs.ir") as registry:
        await async_sync_room_issues(hass, rooms, {"room": {}})
    issues = [call.args[2] for call in registry.async_create_issue.call_args_list]
    assert issues == (["room_room_device_hold_not_stopped"] if reported else [])
