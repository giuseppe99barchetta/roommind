"""Deterministic electrical budget allocation for heat pumps and dehumidifiers."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.util.dt import utcnow

from ..const import CLAIM_SETTLE_SECONDS, STAGGER_MAX_WAIT_SECONDS
from ..utils.device_utils import get_ac_eids, is_compressor_active
from ..utils.sensor_utils import power_to_watts, read_sensor_value

if TYPE_CHECKING:
    from .energy_manager import EnergyManager

_MAX_POWER_READING_AGE_SECONDS = 180.0
# How long a start stays reserved when nothing proves that the meter includes it
_START_RESERVATION_SECONDS = 600.0
# How long a start waits for its device to report on, or stays after it stops
_START_CONFIRM_SECONDS = 120.0

# While an AC is on, its compressor may pause and start again. A drop of at least this
# size between meter readings this close together stays reserved for a while.
# ponytail: fixed size, above the usual steps of one home's meter; make it a setting if needed
_DROP_WATTS = 400.0
_DROP_WINDOW_SECONDS = 180.0
_DROP_RESERVATION_SECONDS = 600.0
_PRIORITY_SECONDS = 1800.0
# Overload: new meter readings in a row above the limit, at least this far apart in total
_OVERLOAD_READINGS = 2
_OVERLOAD_SECONDS = 30.0
_DEHUMIDIFIER = "dehumidifier:"

# Device power readings of a load: watts and when the value last changed
Measurements = Mapping[str, list[tuple[float, datetime]]]


def read_loads(
    hass: HomeAssistant,
    energy: EnergyManager,
    rooms: dict[str, dict],
    budget_w: Callable[[str, str, float], float] | None = None,
) -> dict[str, Any]:
    """Describe the loads RoomMind manages, as keyword arguments for the budget.

    *budget_w(area_id, mode, nominal_w)*: what a room's ACs reserve, by default their estimate.
    """
    running: dict[str, float] = {}
    unknown: set[str] = set()
    measured: dict[str, list[tuple[float, datetime]]] = {}

    def is_unknown(entity_id: str) -> bool:
        state = hass.states.get(entity_id)
        return state is None or state.state in ("unknown", "unavailable")

    for area_id, room in rooms.items():
        acs = get_ac_eids(room.get("devices", []))
        if any(is_compressor_active(hass.states.get(eid)) for eid in acs):
            mode = energy._physical_mode(hass, room, "idle")
            # A mode that cannot be classified (such as heat_cool or auto) counts as heating
            mode = mode if mode in ("heating", "cooling", "dry") else "heating"
            nominal_w = float(room.get("heat_pump_power_watts", 0) or 0)
            running[area_id] = (budget_w or energy.budget_power_w)(area_id, mode, nominal_w)
            power = energy.read_power_breakdown(room)[2]
            for device in room.get("devices", []):
                sensor = hass.states.get(device.get("power_sensor_entity_id") or "")
                changed = getattr(sensor, "last_changed", None)
                if device.get("entity_id") in power and isinstance(changed, datetime):
                    measured.setdefault(area_id, []).append((power[device["entity_id"]], changed))
        elif any(is_unknown(eid) for eid in acs):
            unknown.add(area_id)

        device = room.get("dehumidifier") or {}
        if eid := device.get("entity_id"):
            state = hass.states.get(eid)
            if state is not None and state.state == "on":
                running[f"{_DEHUMIDIFIER}{eid}"] = float(device.get("power_watts", 0))
            elif is_unknown(eid):
                unknown.add(f"{_DEHUMIDIFIER}{eid}")
    return {"running_loads": running, "unknown": unknown, "measured": measured}


def _is_ac(load: str) -> bool:
    return not load.startswith(_DEHUMIDIFIER)


@dataclass(frozen=True)
class PowerBudgetStatus:
    available_watts: float | None
    reserved_watts: float
    enabled: bool
    sensor_age_seconds: float | None = None
    sensor_healthy: bool = True


@dataclass
class _Start:
    """A start that the house meter may not include yet."""

    watts: float
    headroom: float | None  # Available power before the start
    at: datetime  # Compared with sensor times
    since: float  # Monotonic, for the time limits
    last_seen: float
    seen: bool = False  # The device reported on
    shown: float = 0.0  # Part that the meter already includes
    # Head -> watts, in rooms with several AC heads ("" = a start not tied to one head)
    parts: dict[str, float] = field(default_factory=dict)

    @property
    def reserved(self) -> float:
        return self.watts - self.shown


@dataclass
class _Drop:
    """Power that became free while an AC was on, and that it may soon use again."""

    watts: float
    headroom: float  # Before the drop
    since: float


@dataclass
class _Priority:
    """A room a person asked for, which goes before other new starts."""

    choice: tuple  # The room settings that make up the request
    since: float
    waiting: bool = True  # Holds back other starts. Until its first check, it counts as waiting


class PowerBudgetManager:
    """Admit new starts against the house headroom.

    A grant lasts for one cycle. Once its command is sent, or a device turns on
    by itself, it becomes a start. A start stays reserved across cycles, because
    the meter and the device's power readings lag behind. A sudden drop while an
    AC is on is reserved too, because a paused compressor can start again.

    Requests are synchronous, so two rooms cannot use the same headroom.
    """

    def __init__(self) -> None:
        self._available: float | None = None
        self._headroom: float | None = None  # Like available, but below zero above the limit
        self._meter_value: float | None = None
        # When the value last changed. A report time is no proof of a new measurement:
        # an integration can publish an old value again.
        self._meter_changed: datetime | None = None
        self._meter_config: tuple = ()
        self._readings: list[tuple[float, float]] = []  # Recent values: when each last held (monotonic) and headroom
        self._drops: list[_Drop] = []
        # Including unavailable loads that were on. None until the first reading.
        self._running: dict[str, float] | None = None
        self._stopped: list[tuple[float, float]] = []  # Monotonic time and watts not yet seen as a drop
        self._grants: dict[str, float] = {}
        self._starts: dict[str, _Start] = {}
        # Not available since the first reading, so it is unknown whether they were on
        self._never_seen: set[str] = set()
        self._priorities: dict[str, _Priority] = {}  # Oldest request first
        self._denied: dict[str, str] = {}
        self._already_running: set[str] = set()
        self._reading_is_new = False
        self._house_load: float | None = None  # Whole house (W), from the last valid reading
        self._over: list[float] = []  # Times of the new readings in a row above the limit
        self._one_at_a_time = False
        # The last AC start (sent or seen): UTC for meter times, monotonic for the timeout, and whose
        self._last_start: tuple[datetime, float, str, str | None] | None = None
        self._enabled = False
        self._conservative = True
        self._sensor_age_seconds: float | None = None
        self._sensor_healthy = True

    def begin_cycle(
        self,
        hass: HomeAssistant,
        settings: dict,
        running_loads: dict[str, float],
        *,
        unknown: Collection[str] = (),
        measured: Measurements | None = None,
        one_at_a_time: bool = False,
    ) -> None:
        """Drop the last cycle's grants and refresh."""
        self.end_cycle()
        self._denied.clear()
        self.refresh(hass, settings, running_loads, unknown=unknown, measured=measured, one_at_a_time=one_at_a_time)

    def end_cycle(self) -> None:
        """Give back grants whose start was never sent."""
        self._grants.clear()

    def refresh(
        self,
        hass: HomeAssistant,
        settings: dict,
        running_loads: dict[str, float],
        *,
        unknown: Collection[str] = (),
        measured: Measurements | None = None,
        one_at_a_time: bool = False,
    ) -> None:
        """Read the meter and update the starts. Keeps the current cycle's grants.

        *unknown* loads are unavailable, so they count as neither stopped nor started.
        """
        headroom_before = self._available
        self._enabled = bool(settings.get("power_budget_enabled", False))
        self._conservative = settings.get("power_budget_unavailable_behavior", "boiler") == "boiler"
        self._one_at_a_time = one_at_a_time
        self._already_running = set(running_loads)
        self._read_meter(hass, settings)
        now = monotonic()
        self._priorities = {
            load: priority
            for load, priority in self._priorities.items()
            if self._enabled and load not in running_loads and now - priority.since < _PRIORITY_SECONDS
        }
        if not self._enabled:
            self._starts.clear()
            self._running = None
            self._forget_readings()
            return
        before = self._running
        if before is None:
            self._never_seen = set(unknown)
        still_unknown = {load: watts for load, watts in (before or {}).items() if load in unknown}
        self._running = {**still_unknown, **running_loads}
        # Starts first: their rise must not use up a drop
        self._update_starts(running_loads, before, measured or {}, headroom_before)
        self._update_drops(before or {}, self._running)
        self._never_seen &= set(unknown)

    def prioritize(self, load: str, choice: tuple) -> None:
        """Put a person's request first. Repeating it keeps its place. An AC that is on needs none."""
        if self._enabled and load not in self._already_running:
            self._priorities[load] = _Priority(choice, monotonic())

    def priorities(self) -> list[str]:
        """Loads with a person's request, the oldest first."""
        return list(self._priorities)

    def priority_choice(self, load: str) -> tuple | None:
        priority = self._priorities.get(load)
        return priority.choice if priority is not None else None

    def set_priority_waiting(self, load: str, waiting: bool) -> None:
        """Hold back other starts only while this load waits for power."""
        if load in self._priorities:
            self._priorities[load].waiting = waiting

    def release_priority(self, load: str) -> None:
        self._priorities.pop(load, None)

    def _must_wait_for_priority(self, load: str) -> bool:
        for other, priority in self._priorities.items():
            if other == load:
                return False
            if priority.waiting:
                return True
        return False

    def _forget_readings(self) -> None:
        self._readings.clear()
        self._drops.clear()
        self._stopped.clear()

    def _update_drops(self, before: dict[str, float], running: dict[str, float]) -> None:
        now = monotonic()
        self._stopped = [(at, watts) for at, watts in self._stopped if now - at <= _DROP_WINDOW_SECONDS]
        self._stopped += [(now, watts) for load, watts in before.items() if load not in running]
        self._drops = [drop for drop in self._drops if now - drop.since < _DROP_RESERVATION_SECONDS]
        if not any(_is_ac(load) for load in running):
            self._drops.clear()

        headroom = self._headroom
        if headroom is None:
            return
        if not self._starts:  # Otherwise the meter cannot tell which of them it shows
            for drop in self._drops:
                drop.watts = min(drop.watts, max(0.0, headroom - drop.headroom))
            self._drops = [drop for drop in self._drops if drop.watts > 0]

        if not self._reading_is_new:
            if self._readings:
                self._readings[-1] = (now, headroom)  # An unchanged value still holds
            return
        self._readings = [(at, room) for at, room in self._readings if now - at <= _DROP_WINDOW_SECONDS]
        lowest = min((room for _, room in self._readings), default=headroom)
        self._readings.append((now, headroom))
        freed = headroom - lowest
        if freed < _DROP_WATTS:
            return
        self._readings = [(now, headroom)]  # Count this drop once
        stopped, self._stopped = self._stopped, []
        for at, watts in stopped:
            explained = min(freed, watts)
            freed -= explained
            if watts > explained:
                self._stopped.append((at, watts - explained))
        # An AC that has only just turned on did not cause it
        acs = [watts for load, watts in running.items() if _is_ac(load) and load in before]
        if freed < _DROP_WATTS:
            return
        if all(acs):  # Without an estimate, there is no upper limit
            freed = min(freed, sum(acs) - sum(drop.watts for drop in self._drops))
        if freed > 0:
            self._drops.append(_Drop(freed, headroom - freed, now))

    def _update_starts(
        self,
        running_loads: dict[str, float],
        before: dict[str, float] | None,
        measured: Measurements,
        headroom_before: float | None,
    ) -> None:
        now = monotonic()
        for load, watts in running_loads.items():
            start = self._starts.get(load)
            turned_on = before is not None and load not in before and load not in self._never_seen
            if turned_on and (start is None or start.seen):
                start = self._starts[load] = _Start(max(0.0, watts), headroom_before, utcnow(), now, now)
                if _is_ac(load):
                    self.note_start(load)  # Seen now: later than the real start, the safe side
            if start is not None:
                start.seen = True
        for load, start in list(self._starts.items()):
            if self._running and load in self._running:
                start.last_seen = now
            # Not shown by its device yet: kept as long as its group slot, the start may still come
            confirm = _START_CONFIRM_SECONDS if start.seen else max(_START_CONFIRM_SECONDS, CLAIM_SETTLE_SECONDS)
            if now - start.since >= _START_RESERVATION_SECONDS or now - start.last_seen >= confirm:
                del self._starts[load]

        # With several starts or a drop, the meter cannot tell whose load it shows: all stay reserved
        if len(self._starts) != 1 or self._drops or self._available is None or self._meter_changed is None:
            return
        load, start = next(iter(self._starts.items()))
        if start.headroom is None or len(start.parts) > 1:
            return  # Several heads of one room: their device readings do not say whose
        # A cloud reading can be minutes old. It counts only if its value changed after
        # the start, and the meter value changed after that.
        drawn = sum(watts for watts, changed in measured.get(load, []) if start.at < changed < self._meter_changed)
        start.shown = max(start.shown, min(start.watts, drawn, start.headroom - self._available))

    @property
    def reading_is_new(self) -> bool:
        return self._reading_is_new

    @property
    def house_load(self) -> float | None:
        """What the whole house draws (W) by the last valid reading, None without one."""
        return self._house_load

    def overload_confirmed(self) -> bool:
        """Whether new readings in a row have been above the limit for long enough to act."""
        return len(self._over) >= _OVERLOAD_READINGS and self._over[-1] - self._over[0] >= _OVERLOAD_SECONDS

    def note_shed(self) -> None:
        """A load was switched off: the next one needs new readings above the limit again."""
        self._over.clear()

    def _read_meter(self, hass: HomeAssistant, settings: dict) -> None:
        self._headroom = None
        self._house_load = None
        self._reading_is_new = False
        self._sensor_age_seconds = None
        self._sensor_healthy = True
        if not self._enabled:
            self._available = None
            return
        sensor = settings.get("power_sensor")
        state = hass.states.get(sensor) if sensor else None
        if state is not None:
            reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
            if isinstance(reported, datetime):
                age = (utcnow() - reported.astimezone(UTC)).total_seconds()
                self._sensor_age_seconds = max(0.0, age)
                if age > _MAX_POWER_READING_AGE_SECONDS or age < -60:
                    self._available = None
                    self._sensor_healthy = False
                    self._over.clear()
                    return
        raw = read_sensor_value(hass, sensor, "global", "available power")
        try:
            value = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            value = None
        if value is not None and state is not None:
            value = power_to_watts(value, state)
        if value is None or not math.isfinite(value) or value < 0:
            self._available = None
            self._sensor_healthy = False
            self._over.clear()
            return
        max_power = float(settings.get("power_budget_max_watts", 0) or 0)
        reserve = float(settings.get("power_budget_reserve_watts", 0) or 0)
        mode = settings.get("power_sensor_mode")
        self._headroom = (max_power - value if mode == "consumption" else value) - reserve
        self._available = max(0.0, self._headroom)
        self._house_load = value if mode == "consumption" else max_power - value

        config = (sensor, mode, max_power, reserve)
        if config != self._meter_config:
            self._meter_config = config
            self._forget_readings()
        if value != self._meter_value:
            changed = getattr(state, "last_changed", None)
            self._meter_value = value
            self._meter_changed = changed if isinstance(changed, datetime) else None
            self._reading_is_new = True
            if max_power > 0 and self._house_load > max_power:
                self._over.append(monotonic())
            else:
                self._over.clear()

    def request_heat_pump(
        self, load: str, watts: float, already_running: bool, *, restart: bool = False, entity_id: str | None = None
    ) -> bool:
        """Grant a requested start, without charging it twice.

        *restart*: the AC is on, but its paused compressor is about to start, so check it anyway.
        *entity_id*: the head, in rooms with several AC heads; the room's other heads' starts count.
        """
        self._denied.pop(load, None)
        if self._exempt(load, already_running, restart):
            return True
        reason = self._refusal(load, watts, entity_id)
        if reason is not None:
            self._denied[load] = reason
            return False
        self._grants[load] = max(0.0, watts)
        return True

    def would_admit(self, load: str, watts: float, entity_id: str | None = None) -> bool:
        """Whether a start would get its power now. Changes nothing."""
        return self._exempt(load, False, True) or self._refusal(load, watts, entity_id) is None

    def _exempt(self, load: str, already_running: bool, restart: bool) -> bool:
        return not self._enabled or (not restart and (already_running or load in self._already_running))

    def _refusal(self, load: str, watts: float, entity_id: str | None = None) -> str | None:
        """Why a start would be refused now, None if it would be granted. No writes."""
        watts = max(0.0, watts)
        if watts <= 0:
            # An unknown AC rating is never a free zero-watt reservation.
            # The owner must supply a nominal power or enough learned samples.
            return "estimate_missing"
        if self._must_wait_for_priority(load):
            return "manual_priority"
        if self._available is None:
            if not self._conservative:
                # No reading to wait for: AC starts are spaced by the longest wait instead
                return "start_in_progress" if _is_ac(load) and self.stagger_reason(load, entity_id) else None
            return "reading_stale" if self._reading_is_old() else "reading_missing"
        if _is_ac(load) and self.stagger_reason(load, entity_id) is not None:
            return "start_in_progress"
        if self._one_at_a_time and any(
            (self._meter_changed is None or self._meter_changed <= start.at)
            # An unchanged meter holds the next start back at most as long as the stagger does
            and monotonic() - start.since < STAGGER_MAX_WAIT_SECONDS
            for other, start in self._starts.items()
            if other != load or (entity_id is not None and set(start.parts) - {entity_id})
        ):
            return "start_in_progress"
        # The meter already includes running loads. Only grants, recent starts and
        # recent drops still need to be subtracted.
        if self._available - self._pending(load, entity_id) < watts:
            return "insufficient_power"
        return None

    def granted(self, load: str) -> float | None:
        """The watts granted to the load in this cycle, None without a grant."""
        return self._grants.get(load)

    def start(self, load: str, entity_id: str | None = None) -> None:
        """Keep a grant reserved across cycles, because its start command was sent.

        With *entity_id* (rooms with several AC heads) each head keeps its own part: a second
        head's start adds to the room's reservation instead of replacing it.
        """
        watts = self._grants.pop(load, None)
        if watts is None:
            return
        now = monotonic()
        old = self._starts.get(load)
        key = entity_id or ""
        if old is None or (entity_id is None and set(old.parts) <= {""}):
            repeated = old is not None  # The same start sent again: it keeps its turn
            self._starts[load] = _Start(watts, self._available, utcnow(), now, now, parts={key: watts})
        else:
            repeated = entity_id is None or key in old.parts
            # A start without a head never lowers the heads' parts
            part = max(old.parts.get("", 0.0), watts) if entity_id is None else watts
            parts = {**old.parts, key: part}
            self._starts[load] = _Start(
                sum(parts.values()), self._available, utcnow(), now, now, shown=old.shown, parts=parts
            )
        if _is_ac(load) and not repeated:
            self.note_start(load, entity_id)

    def note_start(self, load: str, entity_id: str | None = None) -> None:
        """An AC start was sent or seen: the next one waits for the meter to show it."""
        if self._enabled:
            self._last_start = (utcnow(), monotonic(), load, entity_id)

    def stagger_reason(self, load: str, entity_id: str | None = None) -> str | None:
        """ "start_in_progress" while another AC start is not in a meter value yet, else None.

        One start at a time: three heads started together once tripped the supply. A meter
        value counts only if it changed after the start; an unchanged one waits at most
        STAGGER_MAX_WAIT_SECONDS.
        """
        if not self._enabled:
            return None
        if any(other != load and _is_ac(other) and other not in self._starts for other in self._grants):
            return "start_in_progress"  # Another start granted in this cycle
        last = self._last_start
        if last is None:
            return None
        at, since, owner, owner_eid = last
        if owner == load and (entity_id is None or owner_eid == entity_id):
            return None  # Its own start (a head is given only in rooms with several heads)
        if monotonic() - since >= STAGGER_MAX_WAIT_SECONDS:
            return None
        if self._meter_changed is not None and self._meter_changed > at:
            return None
        return "start_in_progress"

    def denial(self, load: str) -> str | None:
        """Why the load's last request in this cycle was refused."""
        return self._denied.get(load)

    def _reading_is_old(self) -> bool:
        age = self._sensor_age_seconds
        return age is not None and age > _MAX_POWER_READING_AGE_SECONDS

    def _pending(self, excluded: str | None = None, entity_id: str | None = None) -> float:
        grants = sum(watts for load, watts in self._grants.items() if load != excluded)
        starts = sum(
            start.reserved for load, start in self._starts.items() if load != excluded and load not in self._grants
        )
        own = self._starts.get(excluded) if excluded is not None else None
        if own is not None and entity_id is not None and excluded not in self._grants:
            # The room's other heads: all of the start but this head's own part
            starts += max(0.0, own.reserved - own.parts.get(entity_id, 0.0))
        return grants + starts + sum(drop.watts for drop in self._drops)

    def status(self) -> PowerBudgetStatus:
        return PowerBudgetStatus(
            self._available,
            self._pending(),
            self._enabled,
            self._sensor_age_seconds,
            self._sensor_healthy,
        )
