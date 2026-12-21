"""Window delay state machine for RoomMind."""

from __future__ import annotations

import logging
import time
from typing import Any

from ..const import MAX_SENSOR_STALENESS

_LOGGER = logging.getLogger(__name__)

_UNAVAILABLE_STATES = (None, "unavailable", "unknown")

# Per-sensor classification at one poll
_OPEN = "open"  # reads "on"
_CLOSED = "closed"
_HELD_OPEN = "held_open"  # dropped out, last known open, inside the grace period
_HELD_CLOSED = "held_closed"
_UNRESOLVED = "unresolved"  # dropped out with nothing known yet, inside the grace period
_EXPIRED = "expired"  # dropped out for longer than the grace period: counts as closed


def track_dropouts(previous: dict[str, float], sensor_states: dict[str, str | None]) -> dict[str, float]:
    """When each unavailable sensor dropped out (UTC timestamp); a valid reading or a removed sensor clears it."""
    now = time.time()
    # min(): a clock set back must not extend the grace period.
    return {e: min(previous.get(e, now), now) for e, s in sensor_states.items() if s in _UNAVAILABLE_STATES}


class WindowManager:
    """Manages window open/close delay logic per room."""

    def __init__(self) -> None:
        self._open_since: dict[str, float] = {}
        self._closed_since: dict[str, float] = {}
        self._paused: dict[str, bool] = {}
        self._recovery_since: dict[str, float] = {}
        self._recovery_minutes: dict[str, int] = {}
        self._seen: set[str] = set()
        # Per-sensor dropout tracking: last definitive reading (True = open) and
        # when the current unavailable stretch began (#437).
        self._last_known: dict[str, dict[str, bool]] = {}
        self._unavailable_since: dict[str, dict[str, float]] = {}
        self._pending: set[str] = set()
        self._warned: set[tuple[str, str]] = set()
        # Diagnostics: what the last poll saw, who held the room open, and each
        # sensor's last reliable privacy classification (True = private).
        self._observed: dict[str, tuple[float, dict[str, str | None]]] = {}
        self._holding: dict[str, list[str]] = {}
        self._last_holders: dict[str, tuple[float, dict[str, bool | None]]] = {}
        self._privacy: dict[str, dict[str, bool]] = {}
        # Consecutive polls with a sensor actually reading "on" (k_window learning)
        self._open_streak: dict[str, int] = {}

    def is_paused(self, area_id: str) -> bool:
        """Return True if climate control is paused due to open window."""
        return self._paused.get(area_id, False)

    def is_pending(self, area_id: str) -> bool:
        """Return True while the window state is unresolved (sensors unavailable, no known state yet)."""
        return area_id in self._pending

    def peek_open(
        self, area_id: str, sensor_states: dict[str, str | None], since: dict[str, float] | None = None
    ) -> bool | None:
        """Read-only view of the window state for other consumers (dehumidifier, mold DRY).

        Like ``resolve_raw`` but without updating the tracking: ``None`` while the state
        is unresolved (unavailable, nothing known yet, within the grace period).
        *since* replaces the dropout times tracked here, which start over at a reload.
        """
        now = time.time()
        last = self._last_known.get(area_id, {})
        if since is None:
            since = self._unavailable_since.get(area_id, {})
        kinds = {_classify(entity_id, state, last, since, now) for entity_id, state in sensor_states.items()}
        if kinds & {_OPEN, _HELD_OPEN}:
            return True
        return None if _UNRESOLVED in kinds else False

    def resolve_raw(
        self,
        area_id: str,
        sensor_states: dict[str, str | None],
        missing: frozenset[str] = frozenset(),
        private: frozenset[str] = frozenset(),
        public: frozenset[str] = frozenset(),
    ) -> bool | None:
        """Aggregate sensor states into a raw open flag, tolerating transient dropouts.

        Right after an HA restart sensors are briefly ``unavailable``/``unknown``
        (or have no state object yet).  Such a sensor keeps its last known
        reading; with none known the result is ``None`` (pending) and the caller
        must neither start climate control nor call ``update()``.  After
        ``MAX_SENSOR_STALENESS`` of continuous dropout the sensor counts as
        closed again, so a dead sensor cannot block control forever.

        *missing* lists sensors the caller knows no longer exist (no state and no
        registry entry once HA has finished starting).  They count as closed
        right away instead of waiting out the staleness cap.

        *private* / *public* classify sensors for diagnostics: a private signal
        always wins, only a reliable public reading clears it.
        """
        now = time.time()
        last = self._last_known.setdefault(area_id, {})
        since = self._unavailable_since.setdefault(area_id, {})
        privacy = self._privacy.setdefault(area_id, {})
        for stale in set(last) | set(since) | set(privacy):
            if stale not in sensor_states:
                last.pop(stale, None)
                since.pop(stale, None)
                privacy.pop(stale, None)
                self._warned.discard((area_id, stale))
        for entity_id in public - private:
            privacy[entity_id] = False
        for entity_id in private:
            privacy[entity_id] = True

        opened: list[str] = []
        unresolved: list[str] = []
        for entity_id, state in sensor_states.items():
            if entity_id in missing:
                last.pop(entity_id, None)
                since.pop(entity_id, None)
                if (area_id, entity_id) not in self._warned:
                    self._warned.add((area_id, entity_id))
                    _LOGGER.warning("Window sensor %s does not exist, treating as closed", entity_id)
                continue

            if state not in _UNAVAILABLE_STATES:
                last[entity_id] = state == "on"
                since.pop(entity_id, None)
                self._warned.discard((area_id, entity_id))
            else:
                since.setdefault(entity_id, now)
            kind = _classify(entity_id, state, last, since, now)
            if kind in (_OPEN, _HELD_OPEN):
                opened.append(entity_id)
            elif kind == _UNRESOLVED:
                unresolved.append(entity_id)
            elif kind == _EXPIRED and (area_id, entity_id) not in self._warned:
                self._warned.add((area_id, entity_id))
                _LOGGER.warning(
                    "Window sensor %s unavailable for over %ds, treating as closed",
                    entity_id,
                    MAX_SENSOR_STALENESS,
                )

        self._observed[area_id] = (now, dict(sensor_states))
        confirmed = any(sensor_states[e] == "on" for e in opened)
        self._open_streak[area_id] = self._open_streak.get(area_id, 0) + 1 if confirmed else 0
        if opened:
            self._pending.discard(area_id)
            result: bool | None = True
        elif unresolved:
            self._pending.add(area_id)
            result = None
        else:
            self._pending.discard(area_id)
            result = False
        self._holding[area_id] = opened or unresolved
        self._note_holders(area_id)
        return result

    def confirmed_open(self, area_id: str) -> bool:
        """True after two consecutive polls with a sensor really reading "on".

        Both ends of a learning interval then saw the window open: a dropout
        holding the last reading or a closed contact counting down does not count.
        """
        return self._open_streak.get(area_id, 0) >= 2

    def _note_holders(self, area_id: str) -> None:
        """Remember who keeps a pause, so the close countdown can still name it."""
        if not self._paused.get(area_id, False):
            self._last_holders.pop(area_id, None)
            return
        holding = self._holding.get(area_id)
        observed = self._observed.get(area_id)
        if holding and observed:
            privacy = self._privacy.get(area_id, {})
            self._last_holders[area_id] = (observed[0], {e: privacy.get(e) for e in holding})

    def describe(self, area_id: str, close_delay: int) -> dict[str, Any]:
        """Explain the window state at the last poll (diagnostics; tracking is not changed).

        Each sensor carries its privacy classification (True private, False
        public, None never reliably classified): the caller filters it out.
        """
        now = time.time()
        paused = self._paused.get(area_id, False)
        pending = area_id in self._pending
        result: dict[str, Any] = {"paused": paused, "pending": pending}
        open_since = self._open_since.get(area_id)
        if open_since:
            result["open_since"] = round(now - open_since)
        closed_since = self._closed_since.get(area_id)
        if closed_since:
            result["closed_since"] = round(now - closed_since)
        # While pending the unresolved sensor holds the room, not the timer
        result["unlock_in"] = (
            max(0, round(close_delay - (now - closed_since))) if paused and closed_since and not pending else None
        )
        observed = self._observed.get(area_id)
        # observed_at: Unix time of the poll, stable across exports; observed_ago: seconds since it
        result["observed_at"] = round(observed[0], 1) if observed else None
        result["observed_ago"] = round(now - observed[0]) if observed else None
        last = self._last_known.get(area_id, {})
        since = self._unavailable_since.get(area_id, {})
        privacy = self._privacy.get(area_id, {})
        result["sensors"] = {
            entity_id: {
                "state": state,
                "last_known": None if entity_id not in last else "open" if last[entity_id] else "closed",
                "unavailable_for": round(now - since[entity_id]) if entity_id in since else None,
                "private": privacy.get(entity_id),
            }
            for entity_id, state in (observed[1] if observed else {}).items()
        }
        result["holding"] = list(self._holding.get(area_id, []))
        holders = self._last_holders.get(area_id)
        result["last_holders"] = (
            {"observed_ago": round(now - holders[0]), "sensors": dict(holders[1])} if holders else None
        )
        return result

    def update(
        self,
        area_id: str,
        raw_open: bool,
        open_delay: int,
        close_delay: int,
        recovery_minutes: int = 0,
    ) -> bool:
        """Update window state machine and return effective window_open status.

        Returns True if climate should be paused (window considered open after delay).
        """
        now = time.time()
        was_paused = self._paused.get(area_id, False)
        first_observation = area_id not in self._seen
        self._seen.add(area_id)

        if raw_open:
            self._closed_since.pop(area_id, None)
            self._recovery_since.pop(area_id, None)
            self._recovery_minutes.pop(area_id, None)
            if not was_paused:
                if first_observation:
                    # Window already open on first observation (e.g. after HA
                    # restart).  Skip open_delay — the window has been open for
                    # an unknown duration that certainly exceeds any configured
                    # delay.
                    self._paused[area_id] = True
                else:
                    if area_id not in self._open_since:
                        self._open_since[area_id] = now
                    if now - self._open_since[area_id] >= open_delay:
                        self._paused[area_id] = True
        else:
            self._open_since.pop(area_id, None)
            if was_paused:
                if area_id not in self._closed_since:
                    self._closed_since[area_id] = now
                if now - self._closed_since[area_id] >= close_delay:
                    self._paused[area_id] = False
                    self._closed_since.pop(area_id, None)
                    if recovery_minutes > 0:
                        self._recovery_since[area_id] = now
                        self._recovery_minutes[area_id] = recovery_minutes

        self._note_holders(area_id)
        return self._paused.get(area_id, False)

    def recovery_progress(self, area_id: str) -> float:
        """Return the 0..1 gradual-recovery progress after a window closes."""
        since = self._recovery_since.get(area_id)
        minutes = self._recovery_minutes.get(area_id, 0)
        if since is None or minutes <= 0:
            return 1.0
        progress = (time.time() - since) / (minutes * 60)
        if progress >= 1:
            self._recovery_since.pop(area_id, None)
            self._recovery_minutes.pop(area_id, None)
            return 1.0
        return max(0.0, progress)

    def remove_room(self, area_id: str) -> None:
        """Clean up state for a removed room."""
        self._open_since.pop(area_id, None)
        self._closed_since.pop(area_id, None)
        self._paused.pop(area_id, None)
        self._recovery_since.pop(area_id, None)
        self._recovery_minutes.pop(area_id, None)
        self._seen.discard(area_id)
        self._last_known.pop(area_id, None)
        self._unavailable_since.pop(area_id, None)
        self._pending.discard(area_id)
        self._warned = {k for k in self._warned if k[0] != area_id}
        self._observed.pop(area_id, None)
        self._holding.pop(area_id, None)
        self._last_holders.pop(area_id, None)
        self._privacy.pop(area_id, None)
        self._open_streak.pop(area_id, None)


def _classify(
    entity_id: str,
    state: str | None,
    last: dict[str, bool],
    since: dict[str, float],
    now: float,
) -> str:
    """Classify one sensor's reading; a dropout keeps its last reading for the grace period."""
    if state not in _UNAVAILABLE_STATES:
        return _OPEN if state == "on" else _CLOSED
    if now - since.get(entity_id, now) >= MAX_SENSOR_STALENESS:
        return _EXPIRED
    if entity_id in last:
        return _HELD_OPEN if last[entity_id] else _HELD_CLOSED
    return _UNRESOLVED
