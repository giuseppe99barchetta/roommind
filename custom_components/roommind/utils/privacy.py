"""Which entities reveal who is home: their state stays out of diagnostics."""

from __future__ import annotations

from typing import Any

PRIVATE_DEVICE_CLASSES = ("occupancy", "presence", "motion")
PRIVATE_DOMAINS = ("person", "device_tracker")


def is_private_entity(entity_id: str, state: Any, occupancy: set[str] | frozenset[str]) -> bool:
    """True for an occupancy sensor (by configuration), a person/tracker or a motion/presence sensor."""
    if entity_id in occupancy or entity_id.split(".", 1)[0] in PRIVATE_DOMAINS:
        return True
    return state is not None and state.attributes.get("device_class") in PRIVATE_DEVICE_CLASSES


def all_occupancy_sensors(rooms: dict[str, dict]) -> set[str]:
    """Occupancy sensors configured in any room."""
    return {eid for room in rooms.values() for eid in room.get("occupancy_sensors") or []}
