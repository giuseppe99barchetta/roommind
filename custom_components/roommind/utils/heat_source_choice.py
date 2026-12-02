"""A person's heat source choice for the whole house or one room, with an optional end.

Stored as ``{"mode": ..., "until": epoch seconds or None}`` in the settings (house) and in a
room (where "house" follows the house). It only routes the heat: the boiler's own rules
and the power budget still decide.
"""

from __future__ import annotations

from typing import Any

MODES = ("auto", "radiators", "ac", "both")
FOLLOW_HOUSE = "house"
KEY = "heat_source_choice"
DEFAULT_MINUTES = 120


def active_mode(entry: Any, now: float, allowed: tuple[str, ...]) -> str | None:
    """The entry's mode while it applies, None when there is none or it ended."""
    if not isinstance(entry, dict) or entry.get("mode") not in allowed:
        return None
    until = entry.get("until")
    if until is not None and (not isinstance(until, (int, float)) or now >= until):
        return None
    return str(entry["mode"])


def effective_choice(settings: dict, room: dict, now: float) -> str:
    """The choice that applies to a room now: its own, else the house's, else automatic."""
    own = active_mode(room.get(KEY), now, MODES)
    if own is not None:
        return own
    return active_mode(settings.get(KEY), now, MODES) or "auto"


def choose(mode: str, minutes: float, now: float) -> dict[str, Any]:
    """A stored choice. Automatic and "house" never end; 0 minutes means until changed."""
    lasting = mode in ("auto", FOLLOW_HOUSE) or minutes <= 0
    return {"mode": mode, "until": None if lasting else now + minutes * 60}
