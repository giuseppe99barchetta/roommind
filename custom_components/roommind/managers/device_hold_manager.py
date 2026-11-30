"""External holds that keep single AC devices off (for example load shedding).

Only holds requested from outside live here. The power budget, compressor
protection and windows are evaluated again every cycle and are never stored as
holds, so releasing a hold cannot switch them off. Releasing never starts a device.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any

from ..utils.climate_commands import set_held_devices

MAX_HOLD_SECONDS = 24 * 3600.0

_Key = tuple[str, str, str]


@dataclass
class DeviceHold:
    """One hold, identified by device, source and reason. Times are UTC timestamps."""

    entity_id: str
    source: str
    reason: str
    created_at: float
    renewed_at: float
    min_until: float
    expires_at: float
    urgent: bool = False
    allow_fallback: bool = False
    release_requested: bool = False
    # Heat source of the room when the hold began; None means unknown.
    heat_source: str | None = None


class DeviceHoldManager:
    """Keep the holds and publish the held devices to the command gate."""

    def __init__(self) -> None:
        self._holds: dict[_Key, DeviceHold] = {}
        self._publish()

    def _publish(self) -> None:
        set_held_devices(hold.entity_id for hold in self._holds.values())

    def suspend(
        self,
        entity_id: str,
        source: str,
        reason: str,
        *,
        min_duration: float,
        expires_in: float,
        urgent: bool,
        allow_fallback: bool,
        heat_source: str | None,
        now: float,
    ) -> bool:
        """Create or renew a hold. Returns True when it is new.

        A renewal never shortens the hold, and the stricter options win.
        """
        key = (entity_id, source, reason)
        min_until = now + min_duration
        expires_at = max(now + expires_in, min_until)
        hold = self._holds.get(key)
        if hold is None:
            self._holds[key] = DeviceHold(
                entity_id,
                source,
                reason,
                created_at=now,
                renewed_at=now,
                min_until=min_until,
                expires_at=expires_at,
                urgent=urgent,
                allow_fallback=allow_fallback,
                heat_source=heat_source,
            )
            self._publish()
            return True
        self._normalise(hold, now)
        hold.renewed_at = now
        hold.min_until = max(hold.min_until, min_until)
        hold.expires_at = max(hold.expires_at, expires_at)
        hold.urgent = hold.urgent or urgent
        hold.allow_fallback = hold.allow_fallback and allow_fallback
        hold.release_requested = False
        return False

    def release(self, entity_id: str, source: str, reason: str, now: float) -> str:
        """Remove exactly one hold: "released", "pending" (minimum duration) or "not_found"."""
        key = (entity_id, source, reason)
        hold = self._holds.get(key)
        if hold is None:
            return "not_found"
        self._normalise(hold, now)
        if now < hold.min_until:
            hold.release_requested = True
            return "pending"
        del self._holds[key]
        self._publish()
        return "released"

    def expire(self, now: float) -> bool:
        """Drop holds past their deadline or their pending release. Returns True on a change."""
        for hold in self._holds.values():
            self._normalise(hold, now)
        ended = [
            key
            for key, hold in self._holds.items()
            if now >= hold.expires_at or (hold.release_requested and now >= hold.min_until)
        ]
        for key in ended:
            del self._holds[key]
        if ended:
            self._publish()
        return bool(ended)

    def prune(self, known_eids: set[str]) -> bool:
        """Forget devices that are no longer configured. Returns True on a change."""
        removed = [key for key in self._holds if key[0] not in known_eids]
        for key in removed:
            del self._holds[key]
        if removed:
            self._publish()
        return bool(removed)

    def holds(self, entity_id: str) -> list[DeviceHold]:
        return [hold for hold in self._holds.values() if hold.entity_id == entity_id]

    def held_devices(self) -> set[str]:
        return {hold.entity_id for hold in self._holds.values()}

    def fallback_allowed(self, entity_id: str) -> bool:
        """Whether another heat source may take over: every hold on the device must allow it."""
        holds = self.holds(entity_id)
        return bool(holds) and all(hold.allow_fallback for hold in holds)

    def fixed_heat_source(self, entity_ids: set[str]) -> str | None:
        """Heat source a room must keep while these devices are held; None when it is free.

        Without this, a held AC would cool the room until the routing asks for the
        boiler. "none" (no boiler) applies when the source at the start is unknown.
        """
        binding = [hold for hold in self._holds.values() if hold.entity_id in entity_ids and not hold.allow_fallback]
        if not binding:
            return None
        return min(binding, key=lambda hold: hold.created_at).heat_source or "none"

    def snapshot(self) -> dict[_Key, DeviceHold]:
        """Copy of the state, to undo a change that could not be saved."""
        return {key: replace(hold) for key, hold in self._holds.items()}

    def restore(self, before: dict[_Key, DeviceHold]) -> None:
        """Undo a release that could not be saved, keeping holds changed since *before*."""
        for key, old in before.items():
            current = self._holds.get(key)
            if current is None:
                self._holds[key] = old
            elif current.renewed_at == old.renewed_at:
                current.release_requested = old.release_requested
        self._publish()

    def dump(self) -> list[dict[str, Any]]:
        return [asdict(hold) for hold in self._holds.values()]

    def load(self, data: Any, now: float) -> None:
        """Restore saved holds.

        An expired hold keeps blocking until the next ``expire``, so a restart
        alone never starts a device. One with invalid times stays visible and
        ends within a day.
        """
        for entry in data if isinstance(data, list) else []:
            if not isinstance(entry, dict):
                continue
            identity = [entry.get(name) for name in ("entity_id", "source", "reason")]
            if not all(isinstance(value, str) and value for value in identity):
                continue
            entity_id, source, reason = (str(value) for value in identity)
            times = [entry.get(name) for name in ("created_at", "renewed_at", "min_until", "expires_at")]
            if all(_valid_time(value) for value in times):
                created_at, renewed_at, min_until, expires_at = (float(str(value)) for value in times)
            else:
                created_at = renewed_at = min_until = now
                expires_at = now + MAX_HOLD_SECONDS
            heat_source = entry.get("heat_source")
            hold = DeviceHold(
                entity_id,
                source,
                reason,
                created_at=created_at,
                renewed_at=renewed_at,
                min_until=min_until,
                expires_at=expires_at,
                urgent=entry.get("urgent") is True,
                allow_fallback=entry.get("allow_fallback") is True,
                release_requested=entry.get("release_requested") is True,
                heat_source=heat_source if isinstance(heat_source, str) else None,
            )
            self._normalise(hold, now)
            # A hold requested before loading finished is newer than the saved one.
            self._holds.setdefault((entity_id, source, reason), hold)
        self._publish()

    @staticmethod
    def _normalise(hold: DeviceHold, now: float) -> None:
        """Keep the deadlines valid when the clock was set back or the stored data is off."""
        if hold.renewed_at > now:
            shift = hold.renewed_at - now
            hold.renewed_at = now
            hold.created_at = min(hold.created_at, now)
            hold.min_until -= shift
            hold.expires_at -= shift
        hold.expires_at = min(hold.expires_at, hold.renewed_at + MAX_HOLD_SECONDS)
        hold.min_until = min(hold.min_until, hold.expires_at)


def _valid_time(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value > 0
