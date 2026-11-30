"""Integration boundaries for the opt-in adaptive heating fan."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from .conftest import _create_coordinator

AC = "climate.bedroom_ac"
SPEEDS = ["auto", "ultra_high", "low", "medium", "high", "ultra_low"]


def room(enabled=True):
    return {
        "devices": [{"entity_id": AC, "type": "ac", "adaptive_heating_fan": enabled}],
        "room_fan_mode": "high",
        "night_fan_mode": "low",
    }


def set_ac(hass, state="heat", speed="auto", action=None):
    attributes = {"fan_modes": SPEEDS, "fan_mode": speed, "hvac_modes": ["heat", "cool", "off"]}
    if action is not None:
        attributes["hvac_action"] = action
    hass.states.get.side_effect = lambda entity_id: (
        SimpleNamespace(state=state, attributes=attributes) if entity_id == AC else None
    )


async def apply(coordinator, config=None, **kwargs):
    options = {
        "temperature": 16.0,
        "target": 20.0,
        "demand": 1.0,
        "heating_acs": {AC},
        "blocked": False,
        "excluded_eids": set(),
    }
    options.update(kwargs)
    mode = options.pop("mode", "heating")
    night = options.pop("night", False)
    await coordinator._async_apply_adaptive_fan("bedroom", config or room(), mode, night, **options)


@pytest.mark.asyncio
async def test_high_demand_translates_inverted_hisense_speeds(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await coordinator._async_apply_night_fan_mode("bedroom", room(), "heating", False)
        call.assert_not_awaited()  # legacy policy does not compete
        await apply(coordinator)
        call.assert_awaited_once()
        assert call.await_args.args == ("climate", "set_fan_mode", {"entity_id": AC, "fan_mode": "ultra_low"})
        await apply(coordinator)
        call.assert_awaited_once()  # no repeated commands while the device reports stale state


@pytest.mark.asyncio
async def test_night_profile_and_manual_hold_take_priority(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        coordinator.hold_adaptive_fan("bedroom")
        await apply(coordinator)
        call.assert_not_awaited()
        await apply(coordinator, night=True)
        call.assert_awaited_once()
        assert call.await_args.args[2]["fan_mode"] == "low"
        set_ac(hass, speed="low")  # device acknowledged the night-mode command
        profile_room = {**room(), "active_profile": "work"}
        await apply(coordinator, profile_room)
        assert call.await_args.args[2]["fan_mode"] == "auto"
        assert call.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "action", "options", "enabled"),
    [
        ("off", None, {}, True),
        ("fan_only", None, {}, True),
        ("heat", "defrosting", {}, True),
        ("heat", "idle", {}, True),
        ("heat", None, {"blocked": True}, True),
        ("heat", None, {"excluded_eids": {AC}}, True),
        ("heat", None, {"heating_acs": set()}, True),
        ("heat", None, {"demand": 0.0}, True),
        ("heat", None, {"mode": "idle"}, True),
        ("heat", None, {}, False),
    ],
)
async def test_no_fan_command_for_inactive_or_protected_device(
    hass, mock_config_entry, state, action, options, enabled
):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass, state, action=action)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, room(enabled), **options)
        call.assert_not_awaited()


@pytest.mark.asyncio
async def test_fan_failure_does_not_interrupt_hvac_loop(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        call.side_effect = RuntimeError("device refused speed")
        await apply(coordinator)
        await apply(coordinator)
        call.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "mode", "maximum", "expected"),
    [
        (True, "heating", "medium", "medium"),
        (True, "heating", "low", "low"),
        (False, "heating", "medium", "medium"),
        (False, "cooling", "low", "low"),
    ],
)
async def test_automatic_fan_ceiling(hass, mock_config_entry, enabled, mode, maximum, expected):
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room(enabled)
    config["devices"][0]["max_fan_mode"] = maximum
    set_ac(hass, state="heat" if mode == "heating" else "cool", speed="high")
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await coordinator._async_apply_night_fan_mode("bedroom", config, mode, False)
        call.assert_not_awaited()
        await apply(coordinator, config, mode=mode)
        call.assert_awaited_once()
        assert call.await_args.args[2]["fan_mode"] == expected
