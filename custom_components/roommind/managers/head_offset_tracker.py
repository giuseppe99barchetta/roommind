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
_HEAT_RECOVERY_DWELL_S = 300
_HEAT_RECOVERY_MAX_DELTA_K = 8.0
_HEAT_RECOVERY_MAX_OFFSET_K = 6.0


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
    ) -> None:
        """Temporarily compensate a confirmed thermostat stall; never train on it.

        The coordinator only supplies eligible, already-on proportional ACs
        selected by its normal heat-source and safety gates. Hold the recovery
        during a resumed run to avoid causing another compressor stop.
        """
        if (
            not eligible
            or room_temp is None
            or target is None
            or head_temp is None
            or head_setpoint is None
            or not all(math.isfinite(v) for v in (room_temp, target, head_temp, head_setpoint))
            or target - room_temp < 0.5
            or not 0 <= head_temp - room_temp <= _HEAT_RECOVERY_MAX_DELTA_K
        ):
            self._recovery_since.pop(entity_id, None)
            if self._recovery.pop(entity_id, None) is not None:
                self._recovery_end[entity_id] = self._describe_recovery_end(
                    eligible, room_temp, target, head_temp, head_setpoint
                )
            return
        if not idle or target - room_temp < 1.0 or head_temp < head_setpoint:
            self._recovery_since.pop(entity_id, None)
            return
        since = self._recovery_since.setdefault(entity_id, now)
        if now - since >= _HEAT_RECOVERY_DWELL_S:
            # A confirmed stall may need more compensation than is safe to
            # learn permanently. Retain the temporary correction during the
            # resumed run, even as the head sensor warms further.
            offset = min(
                _HEAT_RECOVERY_MAX_OFFSET_K,
                math.floor((head_temp - room_temp) / HEAD_OFFSET_GRID_K) * HEAD_OFFSET_GRID_K,
            )
            self._recovery[entity_id] = max(self._recovery.get(entity_id, 0.0), offset)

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
        for mapping in (self._recovery_since, self._recovery):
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
