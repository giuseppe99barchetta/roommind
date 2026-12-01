"""AC and radiators do not alternate when the outdoor reading moves around its threshold."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from .test_device_holds_cycle import Cycle

CLOCK = "custom_components.roommind.coordinator.time.monotonic"
STABLE = {"heat_source_outdoor_hysteresis": 1.5, "heat_source_min_switch_minutes": 30}


async def _source(home, outdoor, at, room=20.0):
    """Source picked at *at* minutes."""
    home.weather(room=room, outdoor=outdoor)
    with patch(CLOCK, return_value=100_000.0 + at * 60):
        return (await home.cycle())["active_heat_sources"]


@pytest.mark.asyncio
async def test_by_default_the_source_follows_the_reading(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    assert await _source(home, 10.0, 0) == "secondary"
    assert await _source(home, 4.6, 1) == "primary"
    assert await _source(home, 5.4, 2) == "secondary"


@pytest.mark.asyncio
async def test_a_dip_inside_the_band_changes_nothing(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, **STABLE)
    assert await _source(home, 10.0, 0) == "secondary"
    assert await _source(home, 3.8, 1) == "secondary"


@pytest.mark.asyncio
async def test_after_a_switch_the_source_stays_for_the_minimum_time(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, **STABLE)
    assert await _source(home, 10.0, 0) == "secondary"
    assert await _source(home, 2.0, 1) == "primary"  # the first switch does not wait
    assert await _source(home, 10.0, 2) == "primary"
    assert await _source(home, 10.0, 30.9) == "primary"
    assert await _source(home, 10.0, 31.1) == "secondary"


@pytest.mark.asyncio
async def test_the_source_is_remembered_between_two_runs(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, **STABLE)
    assert await _source(home, 10.0, 0) == "secondary"
    home.coordinator._heat_source_states.clear()  # what happens once the room stops heating
    assert await _source(home, 3.8, 20) == "secondary"


@pytest.mark.asyncio
async def test_the_ac_limit_does_not_wait(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, **STABLE)
    home.room["heat_source_ac_min_outdoor"] = 0
    assert await _source(home, 2.0, 0) == "primary"
    assert await _source(home, 10.0, 1) == "secondary"
    assert await _source(home, -1.0, 2) == "primary"
