"""Who is at home: people, only pets, or nobody (Pet Comfort Mode).

One reading per coordinator cycle, shared by the live targets, the MPC lookahead, the analytics
forecast, the entities and the panel. Without ``pet_comfort_enabled`` nothing here has an effect:
presence is read as before, without a delay.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_PET_AWAY_DELAY_MINUTES,
    DEFAULT_PET_COMFORT_HEAT,
    MAX_TARGET_TEMP,
    PET_COMFORT_DEADBAND,
    PRESENCE_UNCERTAIN_HOLD_SECONDS,
    TargetTemps,
)
from ..utils.night_mode import night_progress
from ..utils.presence_utils import PEOPLE_AWAY, PEOPLE_HOME, PEOPLE_UNKNOWN, is_presence_away, people_presence

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

MODE_HOME = "home"
MODE_PETS_ONLY = "pets_only"
MODE_AWAY = "away"
MODE_UNKNOWN = "unknown"

PET_STATES_HOME = ("on", "home")
# A tracker that flips writes the store (one file with everything) at most this often
STAMP_SAVE_INTERVAL_S = 300

Resolver = Callable[[float], TargetTemps]


@dataclass(frozen=True)
class OccupancyStatus:
    """The house as of the last cycle."""

    people: str | None = None  # PEOPLE_*, None: nobody is tracked
    absent: bool = False  # everybody is out and the delay is over
    activation_at: float | None = None  # when a running delay ends
    pets: bool = False
    pets_uncertain: bool = False
    vacation: bool = False
    vacation_pets: bool = False

    @property
    def mode(self) -> str:
        if self.people == PEOPLE_HOME:
            return MODE_HOME
        if self.vacation:  # declared by the user: no delay
            return MODE_PETS_ONLY if self.vacation_pets else MODE_AWAY
        if self.absent:
            return self.next_mode
        return MODE_HOME if self.people == PEOPLE_AWAY else MODE_UNKNOWN

    @property
    def next_mode(self) -> str:
        """What the house is once the delay is over."""
        return MODE_PETS_ONLY if self.pets else MODE_AWAY

    @property
    def pet_active(self) -> bool:
        """Pet targets are in force for the rooms that take part."""
        return self.vacation_pets if self.vacation else self.absent and self.pets


@dataclass(frozen=True)
class PetPlan:
    """A room's pet targets and when they apply."""

    absence: bool  # in place of the presence-away targets
    vacation: bool  # in place of the vacation setback
    heat: float
    cool: float | None
    night_behavior: str = "keep"
    night_heat: float | None = None
    night: tuple[str, str, int] = ("22:00", "07:00", 60)
    off_targets: TargetTemps = field(default_factory=lambda: TargetTemps(None, None))

    def targets(self, ts: float, in_block: bool) -> TargetTemps:
        """Targets at *ts*; *in_block*: the room's schedule is in a comfort block (or it has none).

        The room's own night setback is never added to these.
        """
        if self.night_behavior == "schedule" and not in_block:
            return self.off_targets
        heat = self.heat
        if self.night_behavior == "night_target" and self.night_heat is not None:
            start, end, ramp = self.night
            progress = night_progress(dt_util.as_local(dt_util.utc_from_timestamp(ts)), start, end, ramp)
            heat += (self.night_heat - heat) * progress
        return TargetTemps(heat=heat, cool=_with_band(heat, self.cool))


def _with_band(heat: float, cool: float | None) -> float | None:
    return None if cool is None else min(MAX_TARGET_TEMP, max(cool, heat + PET_COMFORT_DEADBAND))


def _own(room: dict, settings: dict, key: str) -> float | None:
    """The room's value, else the house's."""
    value = room.get(key)
    value = settings.get(key) if value is None else value
    return None if value is None else float(value)


def pet_targets_of(room: dict, settings: dict) -> TargetTemps | None:
    """The configured pet targets of a room (by day), None when it does not take part."""
    if (
        not settings.get("pet_comfort_enabled", False)
        or not room.get("pet_comfort_enabled", True)
        or room.get("is_outdoor", False)
    ):
        return None
    heat = _own(room, settings, "pet_comfort_heat")
    heat = DEFAULT_PET_COMFORT_HEAT if heat is None else heat
    return TargetTemps(heat=heat, cool=_with_band(heat, _own(room, settings, "pet_comfort_cool")))


def vacation_active(settings: dict, now: float) -> bool:
    until = settings.get("vacation_until")
    return until is not None and now < until and settings.get("vacation_temp") is not None


class OccupancyManager:
    """Follows the people and the pets, one update per coordinator cycle."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.status = OccupancyStatus()
        self._absent_since: float | None = None
        self._absent = False
        self._uncertain_since: float | None = None
        self._pets_out_since: float | None = None
        self._pets_last: bool | None = None
        self._saved: dict[str, Any] | None = None  # None: not loaded yet
        self._saved_at: float | None = None
        self._updated_at = 0.0

    # -- state over restarts --

    def _state(self) -> dict[str, Any]:
        state = {
            "absent_since": self._absent_since,
            "absent": self._absent or None,
            "pets_out_since": self._pets_out_since,
            "pets_last": self._pets_last,
        }
        return {key: value for key, value in state.items() if value is not None}

    def _load(self, saved: Any) -> None:
        self._saved = saved if isinstance(saved, dict) else {}

        def stamp(key: str) -> float | None:
            value = (self._saved or {}).get(key)
            return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

        self._absent_since = stamp("absent_since")
        self._absent = self._absent_since is not None and self._saved.get("absent") is True
        self._pets_out_since = stamp("pets_out_since")
        last = self._saved.get("pets_last")
        self._pets_last = last if isinstance(last, bool) else None

    def unsaved(self) -> dict[str, Any] | None:
        """What must be stored now so a restart continues here, None when nothing changed."""
        state = self._state()
        if self._saved is None or state == self._saved:
            return None
        decided = any(state.get(key) != self._saved.get(key) for key in ("absent", "pets_last"))
        age = None if self._saved_at is None else self._updated_at - self._saved_at
        if not decided and age is not None and 0 <= age < STAMP_SAVE_INTERVAL_S:
            return None
        self._saved, self._saved_at = state, self._updated_at
        return state

    # -- reading --

    def update(self, settings: dict, now: float | None = None) -> OccupancyStatus:
        now = self._updated_at = time.time() if now is None else now
        if self._saved is None:
            self._load(settings.get("occupancy_state"))
        if not settings.get("pet_comfort_enabled", False):
            self._absent_since = self._uncertain_since = self._pets_out_since = self._pets_last = None
            self._absent = False
            self.status = OccupancyStatus()
            return self.status

        delay = float(settings.get("pet_away_delay_minutes", DEFAULT_PET_AWAY_DELAY_MINUTES)) * 60
        people = self._read_people(settings, delay, now)
        pets, uncertain = self._read_pets(settings, delay, now)
        vacation = vacation_active(settings, now)
        behavior = settings.get("pet_vacation_behavior", "follow")
        self.status = OccupancyStatus(
            people=people,
            absent=self._absent,
            activation_at=None if self._absent or self._absent_since is None else self._absent_since + delay,
            pets=pets,
            pets_uncertain=uncertain,
            vacation=vacation,
            vacation_pets=vacation and (pets if behavior == "follow" else behavior == "home"),
        )
        return self.status

    def _read_people(self, settings: dict, delay: float, now: float) -> str | None:
        persons = settings.get("presence_persons", []) if settings.get("presence_enabled", False) else []
        people = people_presence(self.hass, persons) if persons else None
        if people == PEOPLE_AWAY:
            self._uncertain_since = None
            if self._absent_since is None or self._absent_since > now:
                self._absent_since = now
            self._absent = self._absent or now - self._absent_since >= delay
        elif people == PEOPLE_UNKNOWN and self._absent_since is not None:
            # A tracker that drops out (a restart) does not end an absence that was certain,
            # but for a short time only: after that, unknown counts as at home again
            if self._uncertain_since is None or self._uncertain_since > now:
                self._uncertain_since = now
            if now - self._uncertain_since >= PRESENCE_UNCERTAIN_HOLD_SECONDS:
                self._absent_since = self._uncertain_since = None
                self._absent = False
        else:
            self._absent_since = self._uncertain_since = None
            self._absent = False
        return people

    def _read_pets(self, settings: dict, delay: float, now: float) -> tuple[bool, bool]:
        """Whether pets are at home, and whether that is a guess."""
        source = settings.get("pet_presence_mode", "always")
        if source != "entities":
            self._pets_out_since = self._pets_last = None
            return source != "manual" or bool(settings.get("pet_manual_present", True)), False
        present = self._pet_entities_present(settings, now)
        if present:
            self._pets_out_since, self._pets_last = None, True
            return True, False
        if present is None:
            # Never an empty house by a guess; "last_known" keeps only an absence that was certain
            keep = settings.get("pet_presence_fallback", "present") == "last_known" and self._pets_last is False
            return not keep, True
        if self._pets_out_since is None or self._pets_out_since > now:
            self._pets_out_since = now
        if now - self._pets_out_since >= delay:
            self._pets_last = False
        return self._pets_last is not False, False

    def _pet_entities_present(self, settings: dict, now: float) -> bool | None:
        """True when any pet is seen, False when all are certainly out, else None."""
        max_age = float(settings.get("pet_presence_max_age_hours", 0) or 0) * 3600
        entries = settings.get("pet_presence_entities", [])
        certain = bool(entries)
        for entry in entries:
            state = self.hass.states.get(entry["entity_id"])
            if state is None or state.state in ("unavailable", "unknown"):
                certain = False
                continue
            reported = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
            if max_age > 0 and isinstance(reported, datetime) and now - reported.timestamp() > max_age:
                certain = False
                continue
            if state.state in (entry.get("states") or PET_STATES_HOME):
                return True
        return False if certain else None

    # -- per room --

    def is_away(self, room: dict, settings: dict) -> bool:
        """Presence-away of a room. Pet Comfort Mode adds the delay when the last person leaves."""
        if not settings.get("pet_comfort_enabled", False):
            return is_presence_away(self.hass, room, settings)
        house = set(settings.get("presence_persons", []))
        own = set(room.get("presence_persons", []))
        if own <= house and (self.status.absent or self.status.people == PEOPLE_AWAY):
            return self.status.absent
        # The people of this room are out while the house is not empty: as without the pet mode
        return bool(own) and own != house and is_presence_away(self.hass, room, settings)

    def pet_plan(self, room: dict, settings: dict) -> PetPlan | None:
        """The room's pet targets while pets are alone at home, else None."""
        targets = pet_targets_of(room, settings)
        status = self.status
        absence = status.absent and status.pets
        if targets is None or targets.heat is None or not (absence or status.vacation_pets):
            return None
        heat, cool = targets.heat, targets.cool
        eco_cool = float(room.get("eco_cool", DEFAULT_ECO_COOL))
        if cool is None and (status.vacation_pets or settings.get("presence_away_action", "eco") != "off"):
            cool = _with_band(heat, eco_cool)  # no pet cooling target: what an empty house has
        off = TargetTemps(None, None)
        if settings.get("schedule_off_action", "eco") != "off":
            off = TargetTemps(
                heat=min(heat, float(room.get("eco_heat", DEFAULT_ECO_HEAT))),
                cool=None if cool is None else max(cool, eco_cool),
            )
        return PetPlan(
            absence=absence,
            vacation=status.vacation_pets,
            heat=heat,
            cool=cool,
            night_behavior=settings.get("pet_night_behavior", "keep"),
            night_heat=_own(room, settings, "pet_night_heat"),
            night=(
                str(room.get("night_start", "22:00")),
                str(room.get("night_end", "07:00")),
                int(room.get("night_ramp_minutes", 60) or 0),
            ),
            off_targets=off,
        )

    # -- planned return --

    def expected_return(self, settings: dict, now: float | None = None) -> float | None:
        """When people are expected back, from the optional entity; None when unknown or past."""
        now = time.time() if now is None else now
        entity_id = settings.get("expected_return_entity") or ""
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        when = dt_util.parse_datetime(state.state)
        if when is not None:
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt_util.get_default_time_zone())
        elif (clock := dt_util.parse_time(state.state)) is not None:
            # A time without a date: its next occurrence
            local = dt_util.as_local(dt_util.utc_from_timestamp(now))
            when = local.replace(hour=clock.hour, minute=clock.minute, second=clock.second, microsecond=0)
            if when.timestamp() <= now:
                when += timedelta(days=1)
        return when.timestamp() if when is not None and when.timestamp() > now else None

    def with_expected_return(self, settings: dict, presence_away: bool, build: Callable[[bool], Resolver]) -> Resolver:
        """Future targets from *build(presence_away)*: the ones for people from their return on.

        The live target does not change before they are back; the planner pre-heats towards it.
        """
        away = build(presence_away)
        back_at = self.expected_return(settings) if presence_away and self.status.absent else None
        if back_at is None:
            return away
        home = build(False)
        return lambda ts: home(ts) if ts >= back_at else away(ts)

    # -- for the panel and the diagnostics --

    def as_dict(self) -> dict[str, Any]:
        status = self.status
        return {
            "mode": status.mode,
            "people": status.people,
            "pets": status.vacation_pets if status.vacation else status.pets,
            "pets_uncertain": status.pets_uncertain,
            "activation_at": status.activation_at,
            "next_mode": status.next_mode,
            "vacation": status.vacation,
            "pet_active": status.pet_active,
        }
