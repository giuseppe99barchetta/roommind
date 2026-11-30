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
    hass.states.get.side_effect = lambda eid: (
        SimpleNamespace(state=state, attributes=attributes) if eid == AC else None
    )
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
