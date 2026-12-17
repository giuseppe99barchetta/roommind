"""Presence detection utilities for RoomMind."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from homeassistant.core import State
from homeassistant.helpers import entity_registry as er

from ..const import MAX_SENSOR_STALENESS

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

# When each unregistered, stateless presence entity was first seen missing (monotonic).
_stateless_since: dict[str, float] = {}

PEOPLE_HOME = "home"
PEOPLE_AWAY = "away"
PEOPLE_UNKNOWN = "unknown"


def is_presence_away(hass: HomeAssistant, room: dict, settings: dict) -> bool:
    """Return True if presence detection says all relevant persons are away.

    Per-room persons take precedence over global persons.
    Fail-safe: unavailable/unknown entities are treated as "home".
    Entities that no longer exist are skipped (see _is_entity_gone).
    """
    if not settings.get("presence_enabled", False):
        return False
    global_persons = settings.get("presence_persons", [])
    if not global_persons:
        return False

    room_persons = room.get("presence_persons", [])
    return people_presence(hass, room_persons if room_persons else global_persons) == PEOPLE_AWAY


def people_presence(hass: HomeAssistant, persons: list[str]) -> str:
    """PEOPLE_HOME, PEOPLE_AWAY or PEOPLE_UNKNOWN (nobody seen, but not everybody is certainly out)."""
    evaluated = 0
    uncertain = False
    for pid in persons:
        state = hass.states.get(pid)
        if state is not None:
            _stateless_since.pop(pid, None)
        if state is None:
            # A deleted entity used to disable presence for the whole room
            # forever (#397): it can no longer be unassigned once it is gone
            # from the global list, and the fail-safe below then pinned the
            # room to "home". Skip it and let the remaining entities decide.
            if _is_entity_gone(hass, pid):
                continue
            uncertain = True  # entity exists but has no state yet
            continue
        if state.state in ("unavailable", "unknown"):
            uncertain = True
            continue
        evaluated += 1
        if _is_entity_home(state):
            return PEOPLE_HOME
    return PEOPLE_AWAY if evaluated > 0 and not uncertain else PEOPLE_UNKNOWN


def _is_entity_gone(hass: HomeAssistant, entity_id: str) -> bool:
    """Return True if *entity_id* has no state because it is gone for good.

    A live entity always has a state, so a missing one means the entity is
    deleted, disabled, or has not been added yet. Only the last case must stay
    fail-safe, and it is the one bounded by startup: until HA has started,
    platforms are still writing their initial states. Registration alone cannot
    make that call — entities without a unique_id (YAML template sensors,
    legacy device trackers) never get a registry entry even while alive.
    """
    if not hass.is_running:
        return False
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None:
        # Registered: only an explicit disable proves it is gone.
        return entry.disabled_by is not None
    # Unregistered: a YAML entity may be briefly stateless (reload), so only one that
    # stays missing for the sensor grace period counts as deleted.
    since = _stateless_since.setdefault(entity_id, time.monotonic())
    return time.monotonic() - since >= MAX_SENSOR_STALENESS


def _is_entity_home(state: State) -> bool:
    """Check if a presence entity indicates someone is home.

    person.*/device_tracker.* use "home"/"not_home"; binary_sensor/input_boolean use "on"/"off";
    a group.* uses the states of its members.
    """
    if state.entity_id.startswith("group."):
        return state.state in ("home", "on")
    if state.entity_id.startswith(("person.", "device_tracker.")):
        return bool(state.state == "home")
    return bool(state.state == "on")
