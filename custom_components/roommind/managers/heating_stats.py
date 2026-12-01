"""Record what the heating does, for the statistics page.

Stored are the single runs of each AC and of the boiler (as their entities report them),
sums per local day, and changed settings. Blocks, pauses and comparisons are worked out
when the page asks (services/heating_report.py), so a changed group also applies to the past.
A run is the time a device is set to heat: its compressor or burner may still stop meanwhile.
"""

from __future__ import annotations

import copy
import logging
from collections import deque
from collections.abc import Collection, Mapping
from datetime import date, timedelta
from typing import Any, NamedTuple

_LOGGER = logging.getLogger(__name__)

KEEP_DAYS = 180  # twice the longest period of the page, for its comparison
# A shorter break (a restart, a lost connection) does not end a run
MAX_GAP_S = 600
# Run flags: the real start or end is not known
CUT_START = 1
CUT_END = 2
# "Too cold" starts here; a smaller difference is normal control
BELOW_TARGET_K = 0.5

# An outdoor sensor is suspected when it drops after AC starts, and faster than before them
CHECK_AFTER_S = 720
CHECK_TOLERANCE_S = 90
CHECK_DROP_K = 1.0
CHECK_KEEP = 8
CHECK_MIN_SUSPICIOUS = 3

# Source names of both planners; "both"/"hybrid" is a boost, not a change of source
_SOURCES = {"primary": "radiators", "boiler": "radiators", "secondary": "ac", "heat_pump": "ac"}


class RoomSample(NamedTuple):
    """A room whose comfort counts now (°C)."""

    temp: float
    target: float


def _empty() -> dict[str, Any]:
    return {
        "last": None,  # last sample
        "runs": [],  # [entity, start, end, flags]
        "open": {},  # entity -> [start, last seen on, flags]
        "seen": {},  # entity -> last time its state was known
        "gaps": [],  # [start, end] without samples
        # day -> s observed, o outdoor [K*s, s], e energy {entity: [kWh, s]}, w waits {reason: room-s},
        #        x source changes, r rooms {area: [s, s too cold, K*s missing]}
        "days": {},
        "sources": {},  # room -> last source
        "settings": {},
        "changes": [],  # [time, setting, old, new]
        "checks": [],  # [time, 1 when the outdoor sensor dropped after an AC start]
    }


class HeatingStats:
    """Collects samples, one per coordinator cycle."""

    def __init__(self) -> None:
        self.data = _empty()
        self._outdoor: deque[tuple[float, float]] = deque()
        self._probe: tuple[float, float, float] | None = None  # start, outdoor before and at the start
        self._acs_on = True  # unknown: the first sample is no start

    def load(self, stored: Any) -> None:
        """Take over stored data; anything unusable starts empty."""
        data = _empty()
        if isinstance(stored, dict) and all(
            key not in stored or isinstance(stored[key], type(default))
            for key, default in data.items()
            if default is not None
        ):
            data.update({key: copy.deepcopy(stored[key]) for key in data if key in stored})
        elif stored:
            _LOGGER.warning("The stored heating statistics cannot be read, starting over")
        self.data = data

    def to_dict(self) -> dict[str, Any]:
        """A copy: it is written while new samples arrive."""
        return copy.deepcopy(self.data)

    @property
    def outdoor_suspect(self) -> bool:
        """Whether the outdoor sensor seems to feel the AC's outdoor unit."""
        flags = [flag for _, flag in self.data["checks"]]
        return bool(sum(flags) >= max(CHECK_MIN_SUSPICIOUS, len(flags) / 2))

    def update(
        self,
        now: float,
        day: str,
        *,
        units: Mapping[str, bool | None],
        outdoor: float | None = None,
        power: Mapping[str, float | None] | None = None,
        waits: Mapping[str, int] | None = None,
        rooms: Mapping[str, RoomSample] | None = None,
        sources: Mapping[str, str | None] | None = None,
        settings: Mapping[str, Any] | None = None,
        not_outdoor: Collection[str] = (),
    ) -> None:
        """Add one sample.

        ``units``: whether each device is set to heat, None while unavailable. ``power`` in W,
        ``waits``: number of rooms waiting per reason. ``not_outdoor``: units without an
        outdoor unit (the boiler).
        """
        elapsed = self._elapsed(now)
        today = self._day(day)
        started = self._update_runs(now, units)

        today["s"] += elapsed
        if outdoor is not None:
            today["o"][0] += outdoor * elapsed
            today["o"][1] += elapsed
        for entity_id, watts in (power or {}).items():
            if watts is not None:
                energy = today["e"].setdefault(entity_id, [0, 0])
                energy[0] += watts * elapsed / 3_600_000
                energy[1] += elapsed
        for reason, count in (waits or {}).items():
            if count:
                today["w"][reason] = today["w"].get(reason, 0) + count * elapsed
        for area_id, sample in (rooms or {}).items():
            missing = max(0.0, sample.target - sample.temp)
            room = today["r"].setdefault(area_id, [0, 0, 0])
            room[0] += elapsed
            room[1] += elapsed if missing > BELOW_TARGET_K else 0
            room[2] += missing * elapsed
        for area_id, name in (sources or {}).items():
            source = _SOURCES.get(name or "")
            if source is not None:
                today["x"] += self.data["sources"].get(area_id, source) != source
                self.data["sources"][area_id] = source
        self._update_settings(now, settings or {})

        acs = {eid for eid in units if eid not in not_outdoor}
        self._check_outdoor(now, outdoor, any(units[eid] for eid in acs), bool(acs & started))

    def _elapsed(self, now: float) -> float:
        """Time since the last sample that can be counted."""
        last = self.data["last"]
        self.data["last"] = now
        if last is None:
            return 0.0
        elapsed = float(now - last)
        if 0 <= elapsed <= MAX_GAP_S:
            return elapsed
        # Nothing was seen (or the clock was set back): no run can be followed across it
        for entity_id in list(self.data["open"]):
            self._close(entity_id)
        self.data["seen"].clear()
        self._forget_outdoor()
        if elapsed > 0:
            self.data["gaps"].append([last, now])
        return 0.0

    def _day(self, day: str) -> dict[str, Any]:
        days = self.data["days"]
        if day not in days:
            days[day] = {"s": 0, "o": [0, 0], "e": {}, "w": {}, "x": 0, "r": {}}
            self._prune(day)
        today: dict[str, Any] = days[day]
        return today

    def _prune(self, day: str) -> None:
        oldest = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
        cutoff = (self.data["last"] or 0) - KEEP_DAYS * 86400
        self.data["days"] = {key: value for key, value in self.data["days"].items() if key >= oldest}
        self.data["runs"] = [run for run in self.data["runs"] if run[2] >= cutoff]
        self.data["gaps"] = [gap for gap in self.data["gaps"] if gap[1] >= cutoff]
        self.data["changes"] = [change for change in self.data["changes"] if change[0] >= cutoff]

    def _close(self, entity_id: str, end: float | None = None) -> None:
        """End a run, at the time it was last seen when its real end is unknown."""
        start, last_on, flags = self.data["open"].pop(entity_id)
        if end is None:
            end, flags = last_on, flags | CUT_END
        self.data["runs"].append([entity_id, start, end, flags])

    def _update_runs(self, now: float, units: Mapping[str, bool | None]) -> set[str]:
        """Follow the runs; returns the devices whose start was seen."""
        running, seen = self.data["open"], self.data["seen"]
        started: set[str] = set()
        for entity_id in [eid for eid in running if eid not in units]:
            self._close(entity_id)
        for entity_id, on in units.items():
            run = running.get(entity_id)
            if run is not None and now - run[1] > MAX_GAP_S:
                self._close(entity_id)
                run = None
            if on is None:
                continue
            known = entity_id in seen and now - seen[entity_id] <= MAX_GAP_S
            seen[entity_id] = now
            if on and run is not None:
                run[1] = now
            elif on:
                running[entity_id] = [now, now, 0 if known else CUT_START]
                if known:
                    started.add(entity_id)
            elif run is not None:
                self._close(entity_id, now)
        return started

    def _update_settings(self, now: float, settings: Mapping[str, Any]) -> None:
        known = self.data["settings"]
        for key, value in settings.items():
            if key in known and known[key] != value:
                self.data["changes"].append([now, key, known[key], value])
                if key == "outdoor_temp_sensor":
                    self.data["checks"].clear()
                    self._forget_outdoor()
        if settings:
            self.data["settings"] = dict(settings)

    def _forget_outdoor(self) -> None:
        self._outdoor.clear()
        self._probe = None
        self._acs_on = True

    def _check_outdoor(self, now: float, outdoor: float | None, acs_on: bool, start_seen: bool) -> None:
        """Compare the outdoor reading around a start of the first AC."""
        if not acs_on:
            self._probe = None
        elif self._probe is not None and now - self._probe[0] >= CHECK_AFTER_S:
            _, before, at_start = self._probe
            self._probe = None
            if outdoor is not None:
                drop = at_start - outdoor
                extra = drop - (before - at_start)
                suspicious = drop >= CHECK_DROP_K and extra >= CHECK_DROP_K
                self.data["checks"] = [*self.data["checks"], [now, int(suspicious)]][-CHECK_KEEP:]
        elif not self._acs_on and start_seen and outdoor is not None:
            wanted = now - CHECK_AFTER_S
            earlier = min(self._outdoor, key=lambda reading: abs(reading[0] - wanted), default=None)
            if earlier is not None and abs(earlier[0] - wanted) <= CHECK_TOLERANCE_S:
                self._probe = (now, earlier[1], outdoor)
        self._acs_on = acs_on
        if outdoor is not None:
            self._outdoor.append((now, outdoor))
        while self._outdoor and now - self._outdoor[0][0] > CHECK_AFTER_S + CHECK_TOLERANCE_S:
            self._outdoor.popleft()
