"""Capacity priority (P3): which room gets the next AC start when slots or power are short."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.roommind.const import CAPACITY_AGING_STEP_MINUTES, CAPACITY_WAIT_GRACE_MINUTES

from .test_device_holds import AC, AREA, OTHER
from .test_group_cap import CAMERA, CAMERA_AC, ThreeRooms
from .test_start_reservations import STUDIO

ROOM_AC = {AREA: AC, STUDIO: OTHER, CAMERA: CAMERA_AC}


def _first_started(home):
    return next(area for area, eid in ROOM_AC.items() if eid in home.running())


@pytest.mark.asyncio
async def test_a_high_priority_room_starts_first(hass, mock_config_entry):
    plain = ThreeRooms(hass, mock_config_entry)
    await plain.cycle()
    default_first = _first_started(plain)
    other = next(area for area in ROOM_AC if area != default_first)

    home = ThreeRooms(hass, mock_config_entry)
    home.rooms[other]["capacity_priority"] = "high"
    data = await home.cycle()
    assert _first_started(home) == other
    assert data["rooms"][other]["capacity_priority"]["effective"] == 2
    assert data["rooms"][other]["capacity_priority"]["reason"] == "configured"


@pytest.mark.asyncio
async def test_a_low_priority_room_starts_last(hass, mock_config_entry):
    plain = ThreeRooms(hass, mock_config_entry)
    await plain.cycle()
    default_first = _first_started(plain)

    home = ThreeRooms(hass, mock_config_entry)
    home.rooms[default_first]["capacity_priority"] = "low"
    await home.cycle()
    assert _first_started(home) != default_first


@pytest.mark.asyncio
async def test_the_priority_entity_raises_a_room_while_on(hass, mock_config_entry):
    plain = ThreeRooms(hass, mock_config_entry)
    await plain.cycle()
    default_first = _first_started(plain)
    other = next(area for area in ROOM_AC if area != default_first)

    home = ThreeRooms(hass, mock_config_entry)
    home.rooms[other]["capacity_priority_entity"] = "input_boolean.guest"
    home.states["input_boolean.guest"] = SimpleNamespace(state="on", attributes={})
    data = await home.cycle()
    assert _first_started(home) == other
    assert data["rooms"][other]["capacity_priority"]["reason"] == "schedule"


@pytest.mark.asyncio
async def test_an_unavailable_priority_entity_keeps_the_configured_priority(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry)
    home.rooms[AREA]["capacity_priority_entity"] = "input_boolean.missing"
    data = await home.cycle()
    tier = data["rooms"][AREA]["capacity_priority"]
    assert (tier["base"], tier["effective"], tier["reason"]) == (1, 1, "none")


@pytest.mark.asyncio
async def test_a_room_held_by_the_group_cap_ages_and_its_wait_ends(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry)
    clock = [1000.0]
    with patch("custom_components.roommind.coordinator.time.monotonic", lambda: clock[0]):
        await home.cycle()
        for watts in (700, 900, 1100):
            home.meter(watts)
            data = await home.cycle()
        waiting = next(area for area, eid in ROOM_AC.items() if eid not in home.running())
        assert data["rooms"][waiting]["compressor_protection_reason"] == "max_active"
        clock[0] += CAPACITY_AGING_STEP_MINUTES * 60 + 1
        home.meter(1150)
        data = await home.cycle()
        tier = data["rooms"][waiting]["capacity_priority"]
        assert (tier["effective"], tier["reason"]) == (2, "aging")
        assert tier["waiting_minutes"] >= CAPACITY_AGING_STEP_MINUTES

        # Not held any more (cap lifted) and still off: the wait ends after the grace
        home.coordinator._capacity_waiting_since[waiting] = clock[0] - 1
        home.coordinator._capacity_quiet_since[waiting] = clock[0] - CAPACITY_WAIT_GRACE_MINUTES * 60 - 1
        home.coordinator._note_capacity_wait(waiting, {})
        assert waiting not in home.coordinator._capacity_waiting_since


def test_aging_caps_above_high(hass, mock_config_entry):
    from .conftest import _create_coordinator

    coordinator = _create_coordinator(hass, mock_config_entry)
    with patch("custom_components.roommind.coordinator.time.monotonic", lambda: 100_000.0):
        coordinator._capacity_waiting_since["r"] = 100_000.0 - 10 * CAPACITY_AGING_STEP_MINUTES * 60
        tier = coordinator._capacity_tier("r", {"capacity_priority": "low"})
    assert (tier["base"], tier["effective"], tier["reason"]) == (0, 3, "aging")


@pytest.mark.asyncio
async def test_a_room_held_only_by_the_cap_says_so(hass, mock_config_entry):
    home = ThreeRooms(hass, mock_config_entry)
    await home.cycle()
    for watts in (700, 900, 1100):
        home.meter(watts)
        data = await home.cycle()
    waiting = next(area for area, eid in ROOM_AC.items() if eid not in home.running())
    assert data["rooms"][waiting]["compressor_protection_reason"] == "max_active"
    assert data["rooms"][waiting]["compressor_protection_detail"] == "cap_only"
    with patch.object(home.coordinator._heating_stats, "update") as update:
        await home.cycle()
    assert update.call_args.kwargs["waits"]["max_active"] == 1  # Counted under its own reason

    home.meter(3300)  # The house at its limit: the power would hold it too
    data = await home.cycle()
    assert data["rooms"][waiting]["compressor_protection_reason"] == "max_active"
    assert data["rooms"][waiting]["compressor_protection_detail"] is None
