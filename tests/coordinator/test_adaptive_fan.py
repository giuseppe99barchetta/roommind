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
async def test_high_demand_uses_the_highest_unambiguous_speed(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await coordinator._async_apply_night_fan_mode("bedroom", room(), "heating", False)
        call.assert_not_awaited()  # legacy policy does not compete
        await apply(coordinator)
        call.assert_awaited_once()
        assert call.await_args.args == ("climate", "set_fan_mode", {"entity_id": AC, "fan_mode": "high"})
        await apply(coordinator)
        call.assert_awaited_once()  # no repeated commands while the device reports stale state


@pytest.mark.asyncio
async def test_a_manual_speed_holds_at_night_then_night_and_profile_apply(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        coordinator.hold_adaptive_fan("bedroom")
        await apply(coordinator)
        await apply(coordinator, night=True)
        await apply(coordinator, {**room(), "active_profile": "work"})
        call.assert_not_awaited()  # The user's speed holds, at night and in a profile too
        coordinator._adaptive_fan_manual_until["bedroom"] = 0  # The hold ends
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


@pytest.mark.asyncio
@pytest.mark.parametrize("maximum", ["", "low", "medium", "high"])
@pytest.mark.parametrize("current", ["auto", "low", "medium", "high", "ultra_low", "ultra_high"])
@pytest.mark.parametrize("temperature", [16.0, 18.5, 19.2, 19.6, 19.9])
async def test_adaptive_control_never_sends_an_ambiguous_ultra_speed(
    hass, mock_config_entry, maximum, current, temperature
):
    """A supervised check found ultra_high stronger than low on an AC that RoomMind treated as quiet."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room()
    config["devices"][0]["max_fan_mode"] = maximum
    set_ac(hass, speed=current)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config, temperature=temperature)
    sent = [args.args[2]["fan_mode"] for args in call.await_args_list]
    assert set(sent) <= {"low", "medium", "high"}
    if maximum in ("low", "medium"):
        assert "high" not in sent
    if maximum == "low":
        assert "medium" not in sent


@pytest.mark.asyncio
async def test_near_target_replaces_ultra_high_with_low(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room()
    config["devices"][0]["max_fan_mode"] = "medium"
    set_ac(hass, speed="ultra_high")
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config, temperature=19.6)
        assert call.await_args.args[2]["fan_mode"] == "low"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preference", "night", "expected"),
    [
        ("quiet", True, "low"),
        ("turbo", True, "medium"),
        ("ultra_high", False, "low"),
        ("ultra_low", False, "medium"),
    ],
)
async def test_capped_preferences_never_send_an_ambiguous_ultra_speed(
    hass, mock_config_entry, preference, night, expected
):
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room(False)
    config["devices"][0]["max_fan_mode"] = "medium"
    config["night_fan_mode" if night else "room_fan_mode"] = preference
    set_ac(hass, speed="auto")
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config, night=night)
        assert call.await_args.args[2]["fan_mode"] == expected


@pytest.mark.parametrize(
    ("desired", "current", "expected"),
    [
        ("", "auto", "medium"),  # No wish: auto has no bound, so it may run above the ceiling
        ("", "ultra_high", "medium"),
        ("", "Level 3", "medium"),  # an unknown vendor name has no bound either
        ("", "low", None),  # a known speed under the ceiling is never raised
        ("", "medium", None),
        ("", "high", "medium"),  # Only lowered when it runs above the ceiling
        ("high", "auto", "medium"),
        ("low", "auto", "low"),
    ],
)
def test_the_ceiling_only_lowers(desired, current, expected):
    from custom_components.roommind.managers.room_climate import capped_fan_mode

    assert capped_fan_mode(["auto", "low", "medium", "high"], desired, "medium", current) == expected
    assert capped_fan_mode(["auto", "low", "medium", "high"], desired, "", current) == (desired or None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("speed", "written"), [("auto", "medium"), ("low", None), ("high", "medium")])
async def test_a_capped_device_without_a_room_speed_is_only_lowered(hass, mock_config_entry, speed, written):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass, speed=speed)
    config = {**room(enabled=False), "room_fan_mode": ""}
    config["devices"][0]["max_fan_mode"] = "medium"
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config)
    sent = [c.args[2]["fan_mode"] for c in call.await_args_list]
    assert sent == ([written] if written else [])


@pytest.mark.asyncio
async def test_a_hand_picked_speed_holds_the_night_speed_of_a_plain_ac(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    set_ac(hass, speed="high")
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        coordinator.hold_adaptive_fan("bedroom")
        await coordinator._async_apply_night_fan_mode("bedroom", room(enabled=False), "heating", True)
        call.assert_not_awaited()
        coordinator._adaptive_fan_manual_until.clear()  # the hold ends
        await coordinator._async_apply_night_fan_mode("bedroom", room(enabled=False), "heating", True)
        assert call.await_args.args == ("climate", "set_fan_mode", {"entity_id": AC, "fan_mode": "low"})


@pytest.mark.asyncio
async def test_a_speed_reset_after_it_was_taken_is_corrected_at_the_normal_pace(hass, mock_config_entry):
    """Studio 2026-12-14: low was taken, a later mode write reset it to auto, and RoomMind waited 15 minutes."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room()
    config["devices"][0]["max_fan_mode"] = "medium"
    clock = [1000.0]
    with (
        patch("custom_components.roommind.coordinator.time.monotonic", side_effect=lambda: clock[0]),
        patch.object(hass.services, "async_call", new_callable=AsyncMock) as call,
    ):
        set_ac(hass, speed="auto")
        await apply(coordinator, config, temperature=19.5, target=20.0)
        assert call.await_args.args[2]["fan_mode"] == "low"
        clock[0] += 30
        set_ac(hass, speed="low")  # the device took it
        await apply(coordinator, config, temperature=19.5, target=20.0)
        clock[0] += 30
        set_ac(hass, speed="auto")  # reset by another command
        await apply(coordinator, config, temperature=19.5, target=20.0)
        assert call.await_count == 1  # no burst of writes
        clock[0] = 1000.0 + 300
        await apply(coordinator, config, temperature=19.5, target=20.0)
        assert call.await_count == 2
        assert call.await_args.args[2]["fan_mode"] == "low"


@pytest.mark.asyncio
async def test_a_device_that_never_takes_the_speed_keeps_the_long_retry(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    clock = [1000.0]
    set_ac(hass, speed="auto")
    with (
        patch("custom_components.roommind.coordinator.time.monotonic", side_effect=lambda: clock[0]),
        patch.object(hass.services, "async_call", new_callable=AsyncMock) as call,
    ):
        for step in range(0, 900, 60):
            clock[0] = 1000.0 + step
            await apply(coordinator)
        assert call.await_count == 1
        clock[0] = 1000.0 + 900
        await apply(coordinator)
        assert call.await_count == 2


@pytest.mark.asyncio
async def test_a_device_that_resets_after_every_write_gets_at_most_one_write_per_five_minutes(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room()
    config["devices"][0]["max_fan_mode"] = "medium"
    clock = [0.0]
    with (
        patch("custom_components.roommind.coordinator.time.monotonic", side_effect=lambda: clock[0]),
        patch.object(hass.services, "async_call", new_callable=AsyncMock) as call,
    ):
        for second in range(0, 3600, 30):
            clock[0] = float(second)
            set_ac(hass, speed="medium" if call.await_count and second % 60 == 0 else "auto")
            await apply(coordinator, config)
    assert 1 <= call.await_count <= 3600 // 300
    assert {c.args[2]["fan_mode"] for c in call.await_args_list} == {"medium"}


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "order", [SPEEDS, list(reversed(SPEEDS)), ["medium", "ultra_low", "ultra_high", "auto", "high", "low"]]
)
async def test_full_mpc_demand_never_exceeds_the_ceiling_in_any_fan_mode_order(hass, mock_config_entry, enabled, order):
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = room(enabled)  # room speed high, above the ceiling
    config["devices"][0]["max_fan_mode"] = "medium"
    attributes = {"fan_modes": order, "fan_mode": "auto", "hvac_modes": ["heat", "off"]}
    hass.states.get.side_effect = lambda entity_id: (
        SimpleNamespace(state="heat", attributes=attributes) if entity_id == AC else None
    )
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config, temperature=15.0, target=22.0, demand=1.0)
    assert [c.args[2]["fan_mode"] for c in call.await_args_list] == ["medium"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("speed", ["auto", "ultra_high"])
async def test_a_night_without_a_night_speed_still_keeps_the_ceiling(hass, mock_config_entry, enabled, speed):
    """An AC powers on in auto; with no night speed RoomMind has no wish, but the ceiling still holds."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = {**room(enabled), "night_fan_mode": ""}
    config["devices"][0]["max_fan_mode"] = "medium"
    set_ac(hass, speed=speed)
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config, night=True)
    assert [c.args[2]["fan_mode"] for c in call.await_args_list] == ["medium"]


@pytest.mark.asyncio
async def test_without_a_ceiling_auto_is_left_alone(hass, mock_config_entry):
    """Other manufacturers and rooms without max_fan_mode keep today's behaviour."""
    coordinator = _create_coordinator(hass, mock_config_entry)
    config = {**room(False), "room_fan_mode": ""}
    set_ac(hass, speed="auto")
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        await apply(coordinator, config)
    call.assert_not_awaited()
