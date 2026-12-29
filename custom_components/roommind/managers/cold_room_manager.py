"""Decide when a cold room, or one without a usable reading, needs an alert.

It looks at the temperature only, so it also works while nothing may heat the room.
It only informs and is no frost protection. The times start again with Home Assistant.
"""

from __future__ import annotations

from collections.abc import Collection
from time import monotonic

COLD = "cold"
NO_READING = "no_reading"
HYSTERESIS_K = 0.5
# Alerts that are due again as soon as the condition returns; the others follow sensors that
# come and go, and must not repeat each time
RESTART_KINDS = (COLD, "pet_cold", "pet_stuck", "pet_hot", "boiler_stopped", "boiler_idle")
REPEAT_S = 12 * 3600


class ColdRoomManager:
    """Follows the rooms, one update per coordinator cycle."""

    def __init__(self) -> None:
        self._since: dict[tuple[str, str], float] = {}
        self._sent: dict[tuple[str, str], float] = {}
        self._active: set[tuple[str, str]] = set()

    def update(
        self,
        area_id: str,
        temp: float | None,
        stale: bool,
        threshold: float,
        delay_s: float,
        now: float | None = None,
    ) -> dict[str, bool]:
        """Alerts to send (True) or to take back (False). A *threshold* of 0 switches both off."""
        now = monotonic() if now is None else now
        enabled = threshold > 0
        readable = temp is not None and not stale
        changes: dict[str, bool] = {}
        if not enabled:
            self._follow(changes, (area_id, COLD), False, delay_s, now)
        elif readable and temp is not None:
            # Without a usable reading, nothing is known about the cold: keep what there is
            limit = threshold + (HYSTERESIS_K if (area_id, COLD) in self._active else 0)
            self._follow(changes, (area_id, COLD), temp < limit, delay_s, now)
        self._follow(changes, (area_id, NO_READING), enabled and not readable, delay_s, now)
        return changes

    def follow(self, area_id: str, kind: str, condition: bool, delay_s: float) -> bool | None:
        """Follow any other condition of a room: True send now, False take back, None nothing to do."""
        changes: dict[str, bool] = {}
        self._follow(changes, (area_id, kind), condition, delay_s, monotonic())
        return changes.get(kind)

    def is_active(self, area_id: str, kind: str) -> bool:
        return (area_id, kind) in self._active

    def _follow(
        self, changes: dict[str, bool], key: tuple[str, str], condition: bool, delay_s: float, now: float
    ) -> None:
        if not condition:
            self._since.pop(key, None)
            if key[1] in RESTART_KINDS:
                self._sent.pop(key, None)
            if key in self._active:
                self._active.discard(key)
                changes[key[1]] = False
            return
        since = self._since.setdefault(key, now)
        last = self._sent.get(key)
        if now - since >= delay_s and (last is None or now - last >= REPEAT_S):
            self._sent[key] = now
            self._active.add(key)
            changes[key[1]] = True

    def forget_except(self, area_ids: Collection[str]) -> set[tuple[str, str]]:
        """Forget all other rooms; returns their alerts, which must be taken back."""
        gone = {key for key in self._active if key[0] not in area_ids}
        self._active -= gone
        for times in (self._since, self._sent):
            for key in [key for key in times if key[0] not in area_ids]:
                del times[key]
        return gone
