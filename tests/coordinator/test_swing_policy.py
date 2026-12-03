"""Opt-in swing policy and protection boundaries."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from .conftest import _create_coordinator

AC = "climate.bedroom_ac"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "action", "power", "night", "blocked", "manual", "expected"),
    [
        ("heat", "heating", 500, False, False, False, "vertical"),
        ("heat", None, 500, False, False, False, "vertical"),
        ("heat", None, 0, False, False, False, None),
        ("heat", "defrosting", 500, False, False, False, None),
        ("off", None, 0, False, False, False, None),
        ("heat", "heating", 500, False, True, False, None),
        ("heat", "heating", 500, False, False, True, None),
        ("heat", "heating", 500, True, False, False, "off"),
    ],
)
async def test_swing_policy(hass, mock_config_entry, state, action, power, night, blocked, manual, expected):
    coordinator = _create_coordinator(hass, mock_config_entry)
    attributes = {"swing_modes": ["off", "vertical"], "swing_mode": "vertical" if night else "off"}
    if action is not None:
        attributes["hvac_action"] = action
    hass.states.get.side_effect = lambda eid: SimpleNamespace(state=state, attributes=attributes) if eid == AC else None
    room = {"devices": [{"entity_id": AC, "type": "ac", "heating_swing_mode": "vertical", "night_swing_mode": "off"}]}
    if manual:
        coordinator.hold_swing_policy("bedroom")
    with (
        patch.object(coordinator._energy_manager, "read_power_breakdown", return_value=(0, 0, {AC: power})),
        patch.object(hass.services, "async_call", new_callable=AsyncMock) as call,
    ):
        for _ in range(2):
            await coordinator._async_apply_swing_policy(
                "bedroom", room, "heating", night, demand=1, heating_acs={AC}, blocked=blocked, excluded_eids=set()
            )
        if expected is None:
            call.assert_not_awaited()
        else:
            call.assert_awaited_once()
            assert call.await_args.args == ("climate", "set_swing_mode", {"entity_id": AC, "swing_mode": expected})


async def _night_then_day(hass, coordinator, room, attributes, *, day_state="heat", before_day=None):
    """Write the night swing, then run one day tick; returns the swing writes of the day tick."""
    state = {"value": "heat"}
    hass.states.get.side_effect = lambda eid: (
        SimpleNamespace(state=state["value"], attributes=attributes) if eid == AC else None
    )
    kwargs = {"demand": 1, "heating_acs": {AC}, "blocked": False, "excluded_eids": set()}
    with (
        patch.object(coordinator._energy_manager, "read_power_breakdown", return_value=(0, 0, {AC: 500})),
        patch.object(hass.services, "async_call", new_callable=AsyncMock) as call,
    ):
        await coordinator._async_apply_swing_policy("bedroom", room, "heating", True, **kwargs)
        assert call.await_args.args[2] == {"entity_id": AC, "swing_mode": "off"}
        attributes["swing_mode"] = "off"
        if before_day:
            before_day()
        state["value"] = day_state
        call.reset_mock()
        await coordinator._async_apply_swing_policy("bedroom", room, "idle", False, **kwargs)
        return [c.args[2]["swing_mode"] for c in call.await_args_list]


def _night_only_room(**extra):
    return {"devices": [{"entity_id": AC, "type": "ac", "night_swing_mode": "off", **extra}]}


@pytest.mark.asyncio
async def test_the_swing_from_before_the_night_comes_back_once(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    attributes = {"swing_modes": ["off", "vertical", "both"], "swing_mode": "both", "hvac_action": "heating"}
    assert await _night_then_day(hass, coordinator, _night_only_room(), attributes) == ["both"]
    assert not coordinator._swing_before_night


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["user_changed", "day_swing", "not_offered"],
)
async def test_the_night_swing_is_left_alone(hass, mock_config_entry, case):
    coordinator = _create_coordinator(hass, mock_config_entry)
    attributes = {"swing_modes": ["off", "vertical", "both"], "swing_mode": "both", "hvac_action": "heating"}
    room = _night_only_room()

    def before_day():
        if case == "user_changed":
            attributes["swing_mode"] = "vertical"
        elif case == "day_swing":
            room["devices"][0]["heating_swing_mode"] = "vertical"
        else:
            attributes["swing_modes"] = ["off", "vertical"]

    writes = await _night_then_day(hass, coordinator, room, attributes, before_day=before_day)
    # With a day swing configured the regular policy may write it, never the remembered one
    assert "both" not in writes
    assert not coordinator._swing_before_night


@pytest.mark.asyncio
async def test_a_device_off_at_dawn_gets_its_swing_back_when_it_runs_again(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    attributes = {"swing_modes": ["off", "vertical", "both"], "swing_mode": "both", "hvac_action": "heating"}
    room = _night_only_room()
    assert await _night_then_day(hass, coordinator, room, attributes, day_state="off") == []
    assert coordinator._swing_before_night
    hass.states.get.side_effect = lambda eid: (
        SimpleNamespace(state="cool", attributes=attributes) if eid == AC else None
    )
    with patch.object(hass.services, "async_call", new_callable=AsyncMock) as call:
        coordinator.hold_swing_policy("bedroom")
        await coordinator._async_apply_swing_policy(
            "bedroom", room, "idle", False, demand=0, heating_acs=set(), blocked=False, excluded_eids=set()
        )
        call.assert_not_awaited()  # a manual swing choice holds
        coordinator._swing_manual_until.clear()
        await coordinator._async_apply_swing_policy(
            "bedroom", room, "idle", False, demand=0, heating_acs=set(), blocked=False, excluded_eids=set()
        )
        assert call.await_args.args[2] == {"entity_id": AC, "swing_mode": "both"}


@pytest.mark.asyncio
async def test_no_memory_when_a_day_swing_exists_or_the_room_goes(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    attributes = {"swing_modes": ["off", "vertical", "both"], "swing_mode": "both", "hvac_action": "heating"}
    hass.states.get.side_effect = lambda eid: (
        SimpleNamespace(state="heat", attributes=attributes) if eid == AC else None
    )
    room = _night_only_room(heating_swing_mode="vertical")
    with (
        patch.object(coordinator._energy_manager, "read_power_breakdown", return_value=(0, 0, {AC: 500})),
        patch.object(hass.services, "async_call", new_callable=AsyncMock),
    ):
        await coordinator._async_apply_swing_policy(
            "bedroom", room, "heating", True, demand=1, heating_acs={AC}, blocked=False, excluded_eids=set()
        )
    assert not coordinator._swing_before_night
    coordinator._swing_before_night[("bedroom", AC)] = ("both", "off")
    with patch("homeassistant.helpers.entity_registry.async_get"):
        coordinator._forget_room("bedroom")
    assert not coordinator._swing_before_night
