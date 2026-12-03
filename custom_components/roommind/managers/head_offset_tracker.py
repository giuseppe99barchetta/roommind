"""Learned offset between an AC's own sensor and the room sensor (upstream #461).

An AC regulates on the sensor in its indoor unit, not on the room sensor RoomMind controls
against. While the compressor runs, that sensor often reads differently from the room: a wall
unit under the ceiling draws its intake from the warm layer, so it reads warm while heating. The
unit then stops at a different room temperature than the setpoint says.

The tracker learns ``T_device - T_room`` per AC for heating, cooling and idle (the three differ).
Upstream reads the state from ``hvac_action``; the fork's coordinator also derives it from the AC's
power sensor (units such as Hisense ConnectLife report no hvac_action), so ``observe`` takes the
state itself. The first minutes after a start or stop are skipped: the offset builds up or fades
with the airflow.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..const import (
    HEAD_OFFSET_ALPHA,
    HEAD_OFFSET_GRID_K,
    HEAD_OFFSET_HYSTERESIS_K,
    HEAD_OFFSET_MAX_K,
    HEAD_OFFSET_MIN_SAMPLES,
    HEAD_OFFSET_SETTLE_S,
)

STATES = ("heat", "cool", "idle")
# A settled positive heating bias can otherwise prevent the compressor from
# ever running long enough to finish calibration. Keep provisional values
# below the normal bound, and never relax the outlier filter for learning.
_HEAT_PROVISIONAL_SAMPLES = 3
_HEAT_PROVISIONAL_MAX_K = 2.5
_HEAT_RECOVERY_DWELL_S = 600  # Two 5-minute cloud power updates: a restarted AC can still read 0 W
_HEAT_RECOVERY_MAX_DELTA_K = 8.0
_HEAT_RECOVERY_MAX_OFFSET_K = 6.0
# Above _HEAT_RECOVERY_MAX_DELTA_K, 6 K can leave the setpoint at or below the
# head reading. The AC's own restart threshold is unknown, so the offset rises
# in steps until the compressor restarts or the setpoint passes the head
# reading, and the room must respond.
_FAR_MAX_DELTA_K = 12.0
_FAR_MAX_OFFSET_K = 10.0
_FAR_STEP_K = 2.0
_FAR_MARGIN_K = 1.0  # The setpoint may pass the head reading by this much
# ponytail: fixed limits based on one home, where a 1 kW AC warmed the room 0.1 K per
# 10-minute report. Derive them from the room's thermal model if slower rooms need it.
_FAR_RESPONSE_K = 0.2
_FAR_RESPONSE_S = 1800
_FAR_JUDGE_S = 900  # A report this late in the response time shows that the room did not warm
_FAR_PAUSE_S = 3600


@dataclass
class _FarRecovery:
    """Supervision of a recovery that has been above the normal gap."""

    temp: float  # Room temperature that has to rise
    since: float
    peak: float  # Highest offset that got its own response time
    setpoint: float | None = None  # Before the last step, which must raise it


class HeadOffsetTracker:
    """Per-AC EMA of the device sensor's offset from the room sensor, for heating, cooling and idle."""

    def __init__(self) -> None:
        # {entity_id: {"heat"|"cool"|"idle": [offset_k, n_samples]}}
        self._offsets: dict[str, dict[str, list[float]]] = {}
        # {entity_id: (state, since)}
        self._state_since: dict[str, tuple[str, float]] = {}
        # {(entity_id, intent): offset on the HEAD_OFFSET_GRID_K grid handed out last}
        self._applied: dict[tuple[str, str], float] = {}
        self._recovery_since: dict[str, float] = {}
        self._recovery: dict[str, float] = {}
        self._far: dict[str, _FarRecovery] = {}
        self._far_paused_until: dict[str, float] = {}
        # {entity_id: (reason, head - room gap)} of the last recovery that ended, diagnostics only
        self._recovery_end: dict[str, tuple[str, float | None]] = {}
        self.dirty = False

    def observe(
        self,
        entity_id: str,
        state: str | None,
        device_temp: float | None,
        room_temp: float | None,
        now: float,
    ) -> None:
        """Fold one reading in. Only readings from a state the device has been in long enough count.

        *state*: "heat", "cool" or "idle"; None (no signal, fan only, unavailable) resets the timer.
        """
        if (
            state not in STATES
            or device_temp is None
            or room_temp is None
            or not (math.isfinite(device_temp) and math.isfinite(room_temp))
        ):
            self._state_since.pop(entity_id, None)
            return
        since = self._state_since.get(entity_id)
        if since is None or since[0] != state:
            self._state_since[entity_id] = (state, now)
            return
        if now - since[1] < HEAD_OFFSET_SETTLE_S:
            return
        delta = device_temp - room_temp
        if abs(delta) > HEAD_OFFSET_MAX_K:
            return
        entry = self._offsets.setdefault(entity_id, {}).get(state)
        if entry is None:
            self._offsets[entity_id][state] = [delta, 1]
        else:
            entry[0] += HEAD_OFFSET_ALPHA * (delta - entry[0])
            entry[1] += 1
        self.dirty = True

    def checkpoint(self, entity_id: str) -> tuple:
        """The entity's recovery state, to undo a rise whose restart was never sent."""
        far = self._far.get(entity_id)
        return (
            self._recovery.get(entity_id),
            None if far is None else _FarRecovery(far.temp, far.since, far.peak, far.setpoint),
            self._recovery_since.get(entity_id),
        )

    def rollback(self, entity_id: str, checkpoint: tuple) -> None:
        """Back to *checkpoint*: a higher offset is never used without its own admission."""
        recovery, far, since = checkpoint
        stores: tuple[dict[str, Any], ...] = (self._recovery, self._far, self._recovery_since)
        for store, value in zip(stores, (recovery, far, since), strict=True):
            if value is None:
                store.pop(entity_id, None)
            else:
                store[entity_id] = value

    def offset(self, entity_id: str, intent: str) -> float:
        """Learned offset, with bounded provisional heating and temporary stall recovery."""
        entry = self._offsets.get(entity_id, {}).get(intent)
        recovery = self._recovery.get(entity_id, 0.0) if intent == "heat" else 0.0
        if entry is None:
            return recovery
        if entry[1] < HEAD_OFFSET_MIN_SAMPLES:
            if intent == "heat" and entry[1] >= _HEAT_PROVISIONAL_SAMPLES and entry[0] > 0:
                provisional = min(_HEAT_PROVISIONAL_MAX_K, round(entry[0] / HEAD_OFFSET_GRID_K) * HEAD_OFFSET_GRID_K)
                return max(provisional, recovery)
            return recovery
        # On a grid with hysteresis: hundredths of EMA noise would move the setpoint of a
        # whole-degree device across a rounding edge
        key = (entity_id, intent)
        applied = self._applied.get(key)
        if applied is None or abs(entry[0] - applied) > HEAD_OFFSET_HYSTERESIS_K:
            applied = round(entry[0] / HEAD_OFFSET_GRID_K) * HEAD_OFFSET_GRID_K + 0.0
            self._applied[key] = applied
        return max(applied, recovery) if recovery else applied

    def update_heating_recovery(
        self,
        entity_id: str,
        *,
        eligible: bool,
        idle: bool,
        room_temp: float | None,
        target: float | None,
        head_temp: float | None,
        head_setpoint: float | None,
        now: float,
        room_age: float | None = None,
        admit: Callable[[], bool] = lambda: True,
    ) -> None:
        """Temporarily compensate a confirmed thermostat stall; never train on it.

        The coordinator only supplies eligible, already-on proportional ACs
        selected by its normal heat-source and safety gates. Hold the recovery
        during a resumed run to avoid causing another compressor stop.

        *admit* is asked before the offset rises, because that can restart the
        compressor. *room_age* is the age in seconds of the last room sensor
        report. A recovery above the normal gap needs it.
        """
        if (
            not eligible
            or room_temp is None
            or target is None
            or head_temp is None
            or head_setpoint is None
            or not all(math.isfinite(v) for v in (room_temp, target, head_temp, head_setpoint))
            or target - room_temp < 0.5
            or not 0 <= round(head_temp - room_temp, 2) <= _FAR_MAX_DELTA_K
        ):
            self._end_recovery(
                entity_id, *self._describe_recovery_end(eligible, room_temp, target, head_temp, head_setpoint)
            )
            return
        gap = round(head_temp - room_temp, 2)
        is_far = gap > _HEAT_RECOVERY_MAX_DELTA_K
        if is_far and (room_age is None or now < self._far_paused_until.get(entity_id, now)):
            self._end_recovery(entity_id, "gap_over_limit", round(gap, 1))
            return
        if entity_id in self._recovery:
            if is_far and entity_id not in self._far:
                self._far[entity_id] = _FarRecovery(room_temp, now, self._recovery[entity_id])
            elif not is_far:
                self._recovery[entity_id] = min(self._recovery[entity_id], _HEAT_RECOVERY_MAX_OFFSET_K)
        far = self._far.get(entity_id)
        if far is not None and (reason := self._missing_response(far, room_temp, room_age, now)) is not None:
            if reason == "no_room_response":
                self._far_paused_until[entity_id] = now + _FAR_PAUSE_S
            self._end_recovery(entity_id, reason, round(gap, 1))
            return
        if not idle or target - room_temp < 1.0 or head_temp < head_setpoint:
            self._recovery_since.pop(entity_id, None)
            return
        since = self._recovery_since.setdefault(entity_id, now)
        if now - since < _HEAT_RECOVERY_DWELL_S:
            return
        if is_far:
            if room_age is not None and room_age <= _FAR_RESPONSE_S:
                self._step_far_recovery(entity_id, room_temp, head_temp, head_setpoint, now, admit)
            return
        # A confirmed stall may need more compensation than is safe to
        # learn permanently. Retain the temporary correction during the
        # resumed run, even as the head sensor warms further.
        offset = min(
            _HEAT_RECOVERY_MAX_OFFSET_K,
            math.floor((head_temp - room_temp) / HEAD_OFFSET_GRID_K) * HEAD_OFFSET_GRID_K,
        )
        if offset > self.offset(entity_id, "heat"):
            if not admit():
                return
            self._recovery_since.pop(entity_id, None)  # A higher offset needs a new confirmation
        self._recovery[entity_id] = max(self._recovery.get(entity_id, 0.0), offset)

    def _step_far_recovery(
        self,
        entity_id: str,
        room_temp: float,
        head_temp: float,
        head_setpoint: float,
        now: float,
        admit: Callable[[], bool],
    ) -> None:
        """Raise the offset by one step, until the setpoint is just above the head reading."""
        far = self._far.get(entity_id)
        if far is not None and far.setpoint is not None and head_setpoint <= far.setpoint:
            return  # The last step did not reach the AC: another one would not help
        current = self.offset(entity_id, "heat")
        needed = min(_FAR_STEP_K, head_temp + _FAR_MARGIN_K - head_setpoint)
        offset = min(_FAR_MAX_OFFSET_K, current + math.ceil(needed / HEAD_OFFSET_GRID_K) * HEAD_OFFSET_GRID_K)
        if offset <= current or not admit():
            return
        if far is None:
            far = self._far[entity_id] = _FarRecovery(room_temp, now, offset)
        elif offset >= far.peak + _FAR_MARGIN_K:  # Smaller differences are only rounding
            far.temp, far.since, far.peak = room_temp, now, offset
        far.setpoint = head_setpoint
        self._recovery[entity_id] = offset
        self._recovery_since.pop(entity_id, None)  # The next step needs a new confirmation

    @staticmethod
    def _missing_response(far: _FarRecovery, room_temp: float, room_age: float | None, now: float) -> str | None:
        """Why the recovery must end, or None while the room responds or still has time."""
        if round(room_temp - far.temp, 2) >= _FAR_RESPONSE_K:
            far.temp, far.since = room_temp, now
            return None
        if now - far.since < _FAR_RESPONSE_S:
            return None
        # A silent sensor says nothing about the room, so it is not a failed attempt
        judged = room_age is not None and now - room_age - far.since >= _FAR_JUDGE_S
        return "no_room_response" if judged else "room_sensor_silent"

    def _end_recovery(self, entity_id: str, reason: str, gap: float | None) -> None:
        self._recovery_since.pop(entity_id, None)
        self._far.pop(entity_id, None)
        if self._recovery.pop(entity_id, None) is not None:
            self._recovery_end[entity_id] = (reason, gap)

    @staticmethod
    def _describe_recovery_end(
        eligible: bool,
        room_temp: float | None,
        target: float | None,
        head_temp: float | None,
        head_setpoint: float | None,
    ) -> tuple[str, float | None]:
        """Name the condition that ended a recovery, and the head gap when known.

        "ineligible" covers every coordinator gate, so it is not a root cause.
        """
        gap = None
        if room_temp is not None and head_temp is not None and math.isfinite(head_temp - room_temp):
            gap = round(head_temp - room_temp, 1)
        if not eligible:
            return "ineligible", gap
        if (
            room_temp is None
            or target is None
            or head_temp is None
            or head_setpoint is None
            or not all(math.isfinite(v) for v in (room_temp, target, head_temp, head_setpoint))
        ):
            return "invalid_reading", gap
        if target - room_temp < 0.5:
            return "near_target", gap
        return ("head_below_room" if head_temp < room_temp else "gap_over_limit"), gap

    def recovery_snapshot(self, entity_id: str) -> dict[str, float | str | None]:
        """Read-only view of the stall recovery.

        "active" means an offset is held here. It does not prove that the AC
        setpoint changed or that the compressor restarted. It has no elapsed
        times, so it changes only on events and stays cheap to record.
        """
        offset = self._recovery.get(entity_id)
        state = "active" if offset is not None else "confirming" if entity_id in self._recovery_since else "inactive"
        reason, gap = self._recovery_end.get(entity_id, (None, None))
        return {"state": state, "offset_k": offset or 0.0, "last_end_reason": reason, "last_end_gap_k": gap}

    def prune(self, known_eids: set[str]) -> None:
        """Drop offsets of devices that are no longer configured anywhere."""
        stale = [eid for eid in self._offsets if eid not in known_eids]
        for eid in stale:
            del self._offsets[eid]
        for eid in [eid for eid in self._state_since if eid not in known_eids]:
            del self._state_since[eid]
        for key in [key for key in self._applied if key[0] not in known_eids]:
            del self._applied[key]
        for mapping in (self._recovery_since, self._recovery, self._far, self._far_paused_until):
            for eid in set(mapping) - known_eids:
                del mapping[eid]
        for eid in set(self._recovery_end) - known_eids:
            del self._recovery_end[eid]
        if stale:
            self.dirty = True

    def get_state(self) -> dict:
        """Persistable state (the settle timers are not kept across restarts)."""
        return {eid: {d: [round(v[0], 3), int(v[1])] for d, v in dirs.items()} for eid, dirs in self._offsets.items()}

    def load_state(self, data: dict) -> None:
        """Restore persisted offsets, skipping malformed entries."""
        self._offsets = {}
        self._applied = {}
        self._recovery = {}
        self._recovery_since = {}
        self._far = {}
        self._far_paused_until = {}
        self._recovery_end = {}
        for eid, dirs in (data or {}).items():
            if not isinstance(dirs, dict):
                continue
            for state, value in dirs.items():
                if state not in STATES:
                    continue
                try:
                    offset, n = float(value[0]), int(value[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if math.isfinite(offset) and abs(offset) <= HEAD_OFFSET_MAX_K:
                    self._offsets.setdefault(eid, {})[state] = [offset, n]
