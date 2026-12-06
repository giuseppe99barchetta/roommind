"""Regression coverage for opt-in schedule OFF precedence during absence."""

from unittest.mock import MagicMock

import pytest

from custom_components.roommind.coordinator import RoomMindCoordinator
from custom_components.roommind.utils import schedule_utils


@pytest.mark.parametrize(
    ("enabled", "schedule_off_action", "state", "cached", "expected"),
    [
        (True, "off", "off", None, None),
        (True, "off", "on", None, 17.0),
        (False, "off", "off", None, 17.0),
        (True, "eco", "off", None, 17.0),
        (True, "off", "unavailable", {}, None),
        (True, "off", "unavailable", None, 17.0),
        (True, "off", None, None, 17.0),
    ],
)
def test_live_away_schedule_policy(
    enabled: bool, schedule_off_action: str, state: str | None, cached: dict | None, expected: float | None
) -> None:
    coordinator = MagicMock()
    coordinator._is_presence_away.return_value = True
    coordinator.hass.states.get.return_value = None if state is None else MagicMock(state=state)
    targets, _reason = RoomMindCoordinator._resolve_target_temps_and_reason(
        coordinator,
        {"eco_heat": 17.0, "eco_cool": 27.0},
        {
            "presence_away_action": "eco",
            "presence_away_respects_schedule": enabled,
            "schedule_off_action": schedule_off_action,
        },
        cached,
        "schedule.room",
    )
    assert targets.heat == expected
    assert targets.cool == (None if expected is None else 27.0)


@pytest.mark.parametrize(
    ("enabled", "schedule_off_action", "blocks", "expected"),
    [
        (True, "off", {}, None),
        (False, "off", {}, 17.0),
        (True, "eco", {}, 17.0),
        (True, "off", None, 17.0),
        (
            True,
            "off",
            {
                day: [{"from": "00:00:00", "to": "23:59:59", "data": {"heat_temperature": 18.5}}]
                for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
            },
            17.0,
        ),
    ],
)
def test_forecast_away_schedule_policy(
    enabled: bool, schedule_off_action: str, blocks: dict | None, expected: float | None
) -> None:
    resolver = schedule_utils.make_target_resolver(
        blocks,
        {"eco_heat": 17.0, "eco_cool": 27.0},
        {
            "presence_away_action": "eco",
            "presence_away_respects_schedule": enabled,
            "schedule_off_action": schedule_off_action,
        },
        presence_away=True,
    )
    targets = resolver(1_750_000_000.0)
    assert targets.heat == expected
    assert targets.cool == (None if expected is None else 27.0)
