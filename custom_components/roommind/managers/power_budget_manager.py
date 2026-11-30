"""Deterministic electrical budget allocation for heat pumps and dehumidifiers."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.util.dt import utcnow

from ..utils.device_utils import get_ac_eids, is_compressor_active
from ..utils.sensor_utils import power_to_watts, read_sensor_value

if TYPE_CHECKING:
    from .energy_manager import EnergyManager

_MAX_POWER_READING_AGE_SECONDS = 180.0
# How long a start stays reserved when nothing proves that the meter includes it
_START_RESERVATION_SECONDS = 600.0
# How long a start waits for its device to report on, or stays after it stops
_START_CONFIRM_SECONDS = 120.0

# Device power readings of a load: watts and when the value last changed
Measurements = Mapping[str, list[tuple[float, datetime]]]


def read_loads(hass: HomeAssistant, energy: EnergyManager, rooms: dict[str, dict]) -> dict[str, Any]:
    """Describe the loads RoomMind manages, as keyword arguments for the budget."""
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
            running[area_id] = energy.budget_power_w(area_id, mode, float(room.get("heat_pump_power_watts", 0) or 0))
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
                running[f"dehumidifier:{eid}"] = float(device.get("power_watts", 0))
            elif is_unknown(eid):
                unknown.add(f"dehumidifier:{eid}")
    return {"running_loads": running, "unknown": unknown, "measured": measured}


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

    @property
    def reserved(self) -> float:
        return self.watts - self.shown


class PowerBudgetManager:
    """Admit new starts against the house headroom.

    A grant lasts for one cycle. Once its command is sent, or a device turns on
    by itself, it becomes a start. A start stays reserved across cycles, because
    the meter and the device's power readings lag behind.

    Requests are synchronous, so two rooms cannot use the same headroom.
    """

    def __init__(self) -> None:
        self._available: float | None = None
        self._meter_at: datetime | None = None
        self._grants: dict[str, float] = {}
        self._starts: dict[str, _Start] = {}
        self._denied: dict[str, str] = {}
        self._already_running: set[str] = set()
        self._known_running: set[str] | None = None  # None until the first reading
        self._one_at_a_time = False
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
        if not self._enabled:
            self._starts.clear()
            self._known_running = None
            return
        self._update_starts(running_loads, unknown, measured or {}, headroom_before)

    def _update_starts(
        self,
        running_loads: dict[str, float],
        unknown: Collection[str],
        measured: Measurements,
        headroom_before: float | None,
    ) -> None:
        now = monotonic()
        known = self._known_running
        for load, watts in running_loads.items():
            start = self._starts.get(load)
            if known is not None and load not in known and (start is None or start.seen):
                start = self._starts[load] = _Start(max(0.0, watts), headroom_before, utcnow(), now, now)
            if start is not None:
                start.seen = True
        self._known_running = set(running_loads) | ((known or set()) & set(unknown))
        for load, start in list(self._starts.items()):
            if load in self._known_running:
                start.last_seen = now
            if now - start.since >= _START_RESERVATION_SECONDS or now - start.last_seen >= _START_CONFIRM_SECONDS:
                del self._starts[load]

        # Several open starts: the meter cannot tell whose load it shows, so all stay reserved
        if len(self._starts) != 1 or self._available is None or self._meter_at is None:
            return
        load, start = next(iter(self._starts.items()))
        if start.headroom is None:
            return
        # A cloud reading can be minutes old. It counts only if its value changed after
        # the start, and the meter reported after that.
        drawn = sum(watts for watts, changed in measured.get(load, []) if start.at < changed < self._meter_at)
        start.shown = max(start.shown, min(start.watts, drawn, start.headroom - self._available))

    def _read_meter(self, hass: HomeAssistant, settings: dict) -> None:
        self._meter_at = None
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
                self._meter_at = reported.astimezone(UTC)
                age = (utcnow() - reported.astimezone(UTC)).total_seconds()
                self._sensor_age_seconds = max(0.0, age)
                if age > _MAX_POWER_READING_AGE_SECONDS or age < -60:
                    self._available = None
                    self._sensor_healthy = False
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
            return
        max_power = float(settings.get("power_budget_max_watts", 0) or 0)
        reserve = float(settings.get("power_budget_reserve_watts", 0) or 0)
        self._available = max(
            0.0, (max_power - value if settings.get("power_sensor_mode") == "consumption" else value) - reserve
        )

    def request_heat_pump(self, load: str, watts: float, already_running: bool) -> bool:
        """Grant a requested start, without charging it twice."""
        self._denied.pop(load, None)
        if not self._enabled or already_running or load in self._already_running:
            return True
        watts = max(0.0, watts)
        reason: str | None = None
        if watts <= 0:
            # An unknown AC rating is never a free zero-watt reservation.
            # The owner must supply a nominal power or enough learned samples.
            reason = "estimate_missing"
        elif self._available is None:
            if not self._conservative:
                return True
            reason = "reading_stale" if self._reading_is_old() else "reading_missing"
        elif self._one_at_a_time and any(
            self._meter_at is None or self._meter_at <= start.at
            for other, start in self._starts.items()
            if other != load
        ):
            reason = "start_in_progress"
        # The meter already includes running loads. Only grants and recent starts
        # still need to be subtracted.
        elif self._available - self._pending(load) < watts:
            reason = "insufficient_power"
        if reason is not None:
            self._denied[load] = reason
            return False
        self._grants[load] = watts
        return True

    def start(self, load: str) -> None:
        """Keep a grant reserved across cycles, because its start command was sent."""
        watts = self._grants.pop(load, None)
        if watts is not None:
            now = monotonic()
            self._starts[load] = _Start(watts, self._available, utcnow(), now, now)

    def denial(self, load: str) -> str | None:
        """Why the load's last request in this cycle was refused."""
        return self._denied.get(load)

    def _reading_is_old(self) -> bool:
        age = self._sensor_age_seconds
        return age is not None and age > _MAX_POWER_READING_AGE_SECONDS

    def _pending(self, excluded: str | None = None) -> float:
        return sum(watts for load, watts in self._grants.items() if load != excluded) + sum(
            start.reserved for load, start in self._starts.items() if load != excluded and load not in self._grants
        )

    def status(self) -> PowerBudgetStatus:
        return PowerBudgetStatus(
            self._available,
            self._pending(),
            self._enabled,
            self._sensor_age_seconds,
            self._sensor_healthy,
        )
