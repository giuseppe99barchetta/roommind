"""One control owner for local and shared physical dehumidifiers."""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic, time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_MOLD_PREVENTION_SUSTAINED_MINUTES,
    DEHUMIDIFIER_USER_OFF_MINUTES,
    MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES,
    MOLD_DEHUMIDIFY_MIN_RH,
    MOLD_HYSTERESIS,
    MOLD_PREVENTION_INEFFECTIVE_RETRY_MINUTES,
    MOLD_RISK_CRITICAL,
    MOLD_RISK_WARNING,
    MOLD_SURFACE_RH_EARLY,
    make_roommind_context,
)
from ..utils.dehumidifier_forecast import DEFAULT_K, K_MAX, heat_gain_c, minutes_to_target, observed_k
from ..utils.humidity_targets import current_season, room_humidity_target
from ..utils.mold_utils import night_dehumidify_band
from ..utils.night_mode import night_phase
from .occupancy_manager import vacation_active
from .power_budget_manager import PowerBudgetManager
from .window_manager import WindowManager

_LOGGER = logging.getLogger(__name__)

FAN_NIGHT = "low"
QUIET_SPEEDS = ("lowest", FAN_NIGHT)  # speeds acceptable at night
FAN_SELECTS = ("select.", "input_select.")  # fan speed entities RoomMind can command
NIGHT_FAN_TRIES = 3  # quiet-speed commands (60 s apart) before a loud read-back stops the night run
# Day fan speed from how far the air is above its target (RH points) and from wall risk.
FAN_LEVELS = ("low", "medium", "high")
FAN_STEPS = (4.0, 9.0)  # gap that raises the level to medium / high
FAN_HYSTERESIS = 2.0  # points the gap must fall below a step before the level drops
MOLD_OVERDRY_MARGIN = 5.0  # RH points below comfort target where mold drying stops
# Once the air reached that floor, a new mold run barely helps the wall: wait before the next one
# (the old 2-point band restarted every 20-30 min). A critical wall or the pre-night window skip the wait.
MOLD_OVERDRY_LATCH_S = MOLD_PREVENTION_INEFFECTIVE_RETRY_MINUTES * 60
PREDRY_LEAD_MINUTES = 60  # before quiet hours an early-risk wall may be dried to the floor once more
# From this wall humidity on the wait is skipped: the wall is a few points from where mold grows.
MOLD_OVERDRY_LATCH_MAX_SURFACE_RH = 75.0
MAX_LAUNDRY_PAUSE_S = 24 * 3600  # a laundry run is not kept alive forever by a unit that never comes back
LEARN_WINDOW_S = 600.0  # measure the drying rate over at least 10 min (sensors are 1% coarse)
LEARN_ALPHA = 0.3  # weight of a new observation in the learned rate
SERVED_FACTOR = 0.5  # a served room dries slower than the host until its own rate is learned
LATENT_HEAT_RATIO = 0.8  # condensing water returns ~0.7-1.4 kWh per kWh drawn; a cautious mid-low value
COMFORT_STOP_MARGIN = 2.0  # comfort demand clears this many RH points above target
QUIET_HOLD_S = 60.0  # keep the media limit through short stops, track changes and dropouts
RUN_HISTORY = 10  # completed runs kept for the predicted-vs-actual readout
STATS_MAX_STEP_S = 120.0  # a longer gap between cycles (HA paused) is not counted as runtime
DEFAULT_LAUNDRY_MINUTES = 180
DEFAULT_VACATION_CYCLE_MINUTES = 60
# A vacation start time is still good this long (a restart, the minimum off time), then it is skipped.
VACATION_CATCH_UP_S = 15 * 60
# What may pass by itself within that time; anything else at a start time skips it. An unreachable unit
# only counts right after a restart, before it was seen for the first time.
VACATION_WAIT_REASONS = ("sensor", "window_unknown", "min_off", "power_shed")


def served_areas(owner: str, config: dict) -> set[str]:
    """The device always serves its host, in addition to selected rooms."""
    return {owner, *config.get("served_area_ids", [])}


def humidity_target(room: dict, season: str | None = None) -> float | None:
    """Use the same opt-in, profile and seasonal targets as AC humidity comfort."""
    return room_humidity_target(room, season)


def fan_level(gap: float, previous: int) -> int:
    """Step up at once, step down only once the gap is clearly below the step."""
    level = sum(gap >= step for step in FAN_STEPS)
    return level if level > previous else min(previous, sum(gap >= step - FAN_HYSTERESIS for step in FAN_STEPS))


def max_fan_level(config: dict) -> int:
    """Keep existing registrations unrestricted; never exceed an explicit cap."""
    cap = config.get("max_fan_speed", "high")
    return FAN_LEVELS.index(cap) if cap in FAN_LEVELS else len(FAN_LEVELS) - 1


def valid_humidity(value: Any) -> float | None:
    """Reject missing, non-finite and impossible humidity readings."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def open_vacation_slot(times: list[str]) -> str | None:
    """The latest local start time ("2026-12-27 09:00") of the last minutes, None when there is none.

    Ages are real time: an hour the clock change repeats counts once, a skipped one comes an hour later.
    """
    now = dt_util.now()
    due = []
    for day in (now, now - timedelta(days=1)):  # yesterday's: just after midnight
        for clock in times:
            hour, minute = clock.split(":")
            at = day.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0, fold=0)
            if 0 <= now.timestamp() - at.timestamp() < VACATION_CATCH_UP_S:
                due.append((at.timestamp(), f"{at:%Y-%m-%d} {clock}"))
    return max(due)[1] if due else None


def _valid_cycle(raw: Any) -> dict | None:
    """A persisted vacation cycle, or None when malformed."""
    if not isinstance(raw, dict) or not isinstance(raw.get("slot"), str) or not isinstance(raw.get("rooms"), list):
        return None
    until = raw.get("until")
    if not isinstance(until, (int, float)) or not math.isfinite(until):
        return None
    rooms = [a for a in raw["rooms"] if isinstance(a, str)]
    out = [a for a in (raw["out"] if isinstance(raw.get("out"), list) else []) if isinstance(a, str)]
    return {"slot": raw["slot"], "until": float(until), "rooms": rooms, "out": out, "ran": raw.get("ran") is True}


def _reliable(mold: tuple) -> bool:
    """False while the wall is only guessed: no outdoor temperature known."""
    return len(mold) < 6 or bool(mold[5])


def _new_learning() -> dict:
    return {"k": list(DEFAULT_K), "k_n": [0] * len(DEFAULT_K), "areas": {}, "runs": []}


def _new_day(date: str) -> dict:
    # energy: "measured" (power sensor only), "estimated" (nominal power used) or None (no power known)
    return {"date": date, "run_min": 0.0, "night_min": 0.0, "cycles": 0, "energy_wh": 0.0, "energy": None}


def _valid_day(raw: Any) -> dict | None:
    """A persisted daily usage record, or None when malformed."""
    if not isinstance(raw, dict) or not isinstance(raw.get("date"), str):
        return None
    try:
        day = {k: float(raw[k]) for k in ("run_min", "night_min", "energy_wh")}
        day["cycles"] = int(raw["cycles"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) and v >= 0 for v in day.values()):
        return None
    energy = raw.get("energy")
    return {"date": raw["date"], **day, "energy": energy if energy in ("measured", "estimated") else None}


def _rounded_day(day: dict | None) -> dict | None:
    if day is None:
        return None
    return {
        **day,
        "run_min": round(day["run_min"]),
        "night_min": round(day["night_min"]),
        "energy_wh": round(day["energy_wh"]) if day["energy"] else None,
    }


@dataclass
class DeviceRuntime:
    observed_on: bool
    on_since: float
    off_since: float
    floor_paused: bool = False
    command: bool | None = None
    command_at: float = -math.inf
    target: float | None = None
    target_at: float = -math.inf
    available: bool = True
    owned_on: bool = False
    user_off_until: float = -math.inf
    mode_at: float = -math.inf
    fan_at: float = -math.inf
    fan_sent: tuple[str, str] | None = None  # (option sent, state read back right after)
    fan_level: int = 1
    fan_tries: int = 0  # quiet-speed commands sent at night while the select still read a loud speed
    mode_tries: int = 0  # native mode commands sent at night during a laundry run
    fan_mode: str | None = None  # native mode those tries were made for
    k: list[float] = field(default_factory=lambda: list(DEFAULT_K))  # learned drying rate per fan level
    k_n: list[int] = field(default_factory=lambda: [0, 0, 0])
    anchors: dict[str, tuple[float, float, int]] = field(default_factory=dict)  # area -> (RH, time, level)
    run: dict | None = None  # drying run being timed: area, target, start, predicted, quiet
    quiet_until: float = -math.inf  # the media limit stays on until then
    start_reason: str | None = None  # why the current/last run started: mold, comfort, laundry, manual
    stop_reason: str | None = None  # why the last run stopped: a pause reason, demand_met, user, tank_full, device
    tick: float | None = None  # last usage accounting time
    shed_until: float = -math.inf  # switched off for a power overload: no restart before then
    on_wall: float = field(default_factory=time)  # on_since as a UTC timestamp, persisted for a mold run
    cycle_slot: str | None = None  # vacation start time a start would answer now
    boot_until: float = -math.inf  # not seen since a restart: until then it may still come back


class DehumidifierManager:
    """Collect requests first, allocate once, then command each physical device."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.lock = asyncio.Lock()
        self.devices: dict[str, dict] = {}
        self.runtime: dict[str, DeviceRuntime] = {}
        # Learned drying rates per entity; outlives runtime resets and is persisted by the store.
        self.learned: dict[str, dict] = {}
        self.dirty = False  # learning changed since the coordinator last persisted it
        self.assignments: dict[str, str] = {}
        self.requests: dict[str, str] = {}
        self._comfort: set[str] = set()
        self._mold_dry: dict[str, float] = {}  # area -> monotonic time the over-dry wait ends
        self._windows = WindowManager()
        self._previous_requests: dict[str, list[str]] = {}
        self._previous_kinds: dict[str, str] = {}  # area -> last cycle's demand
        # Mold runs RoomMind was running before a restart: entity -> (rooms, UTC start).
        self._mold_restored: dict[str, tuple[list[str], float]] = {}
        self._mold_allowed = False  # mold prevention may use a dedicated dehumidifier
        self._night_band = night_dehumidify_band({})
        self._sustained_s = 0.0  # how long a wall must stay at a device's vacation start
        self._vacation_wall_since: dict[tuple[str, str, float], float] = {}  # (entity, area, start) -> since when
        self._windows_open: dict = {}  # raw window state per room, this cycle (None: not known yet)
        # Devices RoomMind was running before a restart; honoured on the first prepare() only.
        self._owned_restored: set[str] = set()
        # Laundry runs: entity -> {"until": UTC timestamp, "previous": state to restore}; persisted.
        self.laundry: dict[str, dict] = {}
        self.laundry_dirty = False
        self._restore: dict[str, dict] = {}  # ended laundry runs whose previous state is still to apply
        # Manual runs kept in a quiet mode until the morning: entity -> state to restore then.
        # shortcut: not persisted, a restart that night leaves the quiet mode; store it if that matters.
        self._morning: dict[str, dict] = {}

    def load_laundry(self, data: Any) -> None:
        """Restore laundry runs that outlived a restart, ignoring garbage."""
        self.laundry = {}
        for eid, entry in (data if isinstance(data, dict) else {}).items():
            previous = entry.get("previous") if isinstance(entry, dict) else None
            until = entry.get("until") if isinstance(entry, dict) else None
            if isinstance(until, (int, float)) and math.isfinite(until) and isinstance(previous, dict):
                paused = entry.get("paused")
                self.laundry[eid] = {
                    "until": float(until),
                    "paused": float(paused) if isinstance(paused, (int, float)) and math.isfinite(paused) else 0.0,
                    "previous": {
                        "on": bool(previous.get("on")),
                        "owned": bool(previous.get("owned")),
                        "mode": previous.get("mode") if isinstance(previous.get("mode"), str) else None,
                        "fan": previous.get("fan") if isinstance(previous.get("fan"), str) else None,
                    },
                }

    def start_laundry(self, entity_id: str, minutes: float) -> float | None:
        """Start a laundry run, or extend a running one by ``minutes``. Returns the end (UTC timestamp)."""
        device = self.devices.get(entity_id)
        runtime = self.runtime.get(entity_id)
        if device is None or runtime is None:
            return None
        entry = self.laundry.get(entity_id)
        if entry is not None:
            entry["until"] = max(entry["until"], time()) + minutes * 60
        else:
            state = self.hass.states.get(entity_id)
            fan = self.hass.states.get(str(device["config"].get("fan_entity") or ""))
            pending = monotonic() - runtime.command_at < 60
            on = bool(runtime.command) if pending else device["state"] == "on"
            mode = state.attributes.get("mode") if state is not None else None
            morning = self._morning.pop(entity_id, None)
            if (
                morning
                and state is not None
                and state.state == "on"
                and mode == morning["quiet"]
                and not runtime.owned_on
            ):
                mode = morning["mode"]  # still the user's run in our quiet mode, not a newer choice
            entry = self.laundry[entity_id] = {
                "until": time() + minutes * 60,
                "previous": {
                    "on": on,
                    "owned": runtime.owned_on,
                    "mode": mode,
                    "fan": fan.state if fan is not None and fan.state not in ("unknown", "unavailable") else None,
                },
            }
            runtime.owned_on = runtime.owned_on or on  # a laundry run is RoomMind's, even on a running unit
            runtime.user_off_until = -math.inf
            runtime.mode_at = -math.inf
            runtime.fan_sent = None
            if on:
                runtime.start_reason = "laundry"
        self._restore.pop(entity_id, None)
        self.laundry_dirty = True
        return float(entry["until"])

    def stop_laundry(self, entity_id: str) -> bool:
        """End a laundry run now; the previous state is restored on the next cycle."""
        if entity_id not in self.laundry:
            return False
        self._end_laundry(entity_id, restore=True)
        return True

    def _end_laundry(self, entity_id: str, *, restore: bool) -> None:
        entry = self.laundry.pop(entity_id)
        if (runtime := self.runtime.get(entity_id)) is not None:
            runtime.fan_tries = runtime.mode_tries = 0  # what the laundry mode refused says nothing of the next run
        if restore:
            self._restore[entity_id] = entry["previous"]
        self.laundry_dirty = True

    def _today(self, eid: str) -> dict:
        """Today's usage record; yesterday's is kept for one day."""
        entry = self.learned[eid]
        date = dt_util.now().date().isoformat()
        day = entry.get("today")
        if day is None or day["date"] != date:
            yesterday = (dt_util.now().date() - timedelta(days=1)).isoformat()
            if day is not None and day["date"] == yesterday:
                entry["yesterday"] = day
            else:
                entry.pop("yesterday", None)  # HA was down for more than a day
            day = entry["today"] = _new_day(date)
            self.dirty = True
        return day

    def _account(
        self, eid: str, runtime: DeviceRuntime, config: dict, on: bool, night: bool, elapsed: float, now: float
    ) -> None:
        """Daily runtime, night runtime, cycles and energy (measured or from the nominal power)."""
        day = self._today(eid)
        runtime.tick = now
        if not on or not elapsed:
            return
        day["run_min"] += elapsed / 60
        if night:
            day["night_min"] += elapsed / 60
        measured = self._power_w(config)
        nominal = float(config.get("power_watts", 0) or 0)
        if measured is not None:
            day["energy_wh"] += measured * elapsed / 3600
            day["energy"] = day["energy"] or "measured"
        elif nominal > 0:
            day["energy_wh"] += nominal * elapsed / 3600
            day["energy"] = "estimated"

    def load_owned(self, data: Any) -> list[str | dict]:
        """Restore the devices whose run RoomMind owned before a restart, ignoring garbage.

        An entry is an entity id, or for a mold run a dict with its rooms and UTC start.
        """
        self._owned_restored, self._mold_restored = set(), {}
        for entry in data if isinstance(data, list) else []:
            eid = entry.get("entity_id") if isinstance(entry, dict) else entry
            if not isinstance(eid, str):
                continue
            self._owned_restored.add(eid)
            rooms, since = (entry.get("mold_rooms"), entry.get("on_since")) if isinstance(entry, dict) else (None, None)
            if (
                isinstance(rooms, list)
                and rooms
                and all(isinstance(a, str) for a in rooms)
                and isinstance(since, (int, float))
                and math.isfinite(since)
            ):
                self._mold_restored[eid] = (sorted(rooms), float(since))
        return [
            {"entity_id": eid, "mold_rooms": self._mold_restored[eid][0], "on_since": self._mold_restored[eid][1]}
            if eid in self._mold_restored
            else eid
            for eid in sorted(self._owned_restored)
        ]

    def owned_state(self) -> list[str | dict]:
        """Devices whose current run RoomMind started or adopted, for persistence; a mold run with its rooms."""
        owned: list[str | dict] = []
        for eid, runtime in sorted(self.runtime.items()):
            if not runtime.owned_on:
                continue
            device = self.devices.get(eid) or {}
            rooms = sorted(a for a in device.get("requesting_rooms", []) if self.requests.get(a) == "mold")
            owned.append({"entity_id": eid, "mold_rooms": rooms, "on_since": round(runtime.on_wall)} if rooms else eid)
        return owned

    def room_humidity(self, room: dict, measured: float | None) -> float | None:
        """Only a host without a configured external sensor may use its device."""
        if room.get("humidity_sensor"):
            return valid_humidity(measured)
        config = room.get("dehumidifier") or {}
        eid = config.get("entity_id", "")
        state = self.hass.states.get(eid) if eid.startswith("humidifier.") else None
        if state is not None and state.state not in ("unknown", "unavailable"):
            return valid_humidity(state.attributes.get("current_humidity"))
        return valid_humidity(measured)

    def load_learned(self, data: dict) -> None:
        """Restore persisted drying rates, ignoring anything malformed."""
        size = len(DEFAULT_K)

        def rates(raw: Any) -> dict | None:
            try:
                k = [float(v) for v in raw["k"]]
                k_n = [int(v) for v in raw["k_n"]]
            except (KeyError, TypeError, ValueError, OverflowError):
                return None
            ok = len(k) == len(k_n) == size and all(0 < v <= K_MAX for v in k) and all(n >= 0 for n in k_n)
            return {"k": k, "k_n": k_n} if ok else None

        def number(value: Any) -> bool:
            return isinstance(value, (int, float)) and math.isfinite(value)

        if not isinstance(data, dict):
            return
        for eid, entry in data.items():
            own = rates(entry) if isinstance(entry, dict) else None
            if own is None:
                continue
            areas = {
                a: r
                for a, raw in (entry["areas"] if isinstance(entry.get("areas"), dict) else {}).items()
                if (r := rates(raw)) is not None
            }
            runs = [
                {"predicted": float(r["predicted"]), "actual": float(r["actual"])}
                for r in (entry["runs"] if isinstance(entry.get("runs"), list) else [])
                if isinstance(r, dict) and number(r.get("predicted")) and number(r.get("actual"))
            ][-RUN_HISTORY:]
            self.learned[eid] = {**own, "areas": areas, "runs": runs}
            for key in ("today", "yesterday"):
                if (day := _valid_day(entry.get(key))) is not None:
                    self.learned[eid][key] = day
            if (cycle := _valid_cycle(entry.get("cycle"))) is not None:
                self.learned[eid]["cycle"] = cycle
            if eid in self.runtime:
                self.runtime[eid].k, self.runtime[eid].k_n = own["k"], own["k_n"]

    def prepare(self, rooms: dict, settings: dict, humidities: dict, raw_windows: dict) -> None:
        """Snapshot availability and host constraints before evaluating any room."""
        self._previous_requests = {eid: d["requesting_rooms"] for eid, d in self.devices.items()}
        self._previous_kinds = dict(self.requests)
        self._mold_allowed = bool(
            settings.get("mold_prevention_enabled") and settings.get("mold_prevention_dehumidification_enabled", True)
        )
        self._night_band = night_dehumidify_band(settings)
        self._sustained_s = 60 * max(
            0.0, float(settings.get("mold_prevention_sustained_minutes", DEFAULT_MOLD_PREVENTION_SUSTAINED_MINUTES))
        )
        on_vacation = vacation_active(settings, time())
        self._windows_open = raw_windows
        previous_owners = {d["owner_area_id"] for d in self.devices.values()}
        self.devices = {}
        self.assignments = {}
        self.requests = {}
        now = monotonic()
        for owner, room in sorted(rooms.items()):
            config = room.get("dehumidifier")
            if not config:
                continue
            eid = config["entity_id"]
            laundry = self.laundry.get(eid)
            if laundry is not None and time() >= laundry["until"]:
                self._end_laundry(eid, restore=True)
                laundry = None
            state = self.hass.states.get(eid)
            available = (
                state is not None
                and state.state in ("on", "off")
                and (not eid.startswith("humidifier.") or state.attributes.get("device_class") == "dehumidifier")
            )
            on = available and state.state == "on"
            learned = self.learned.setdefault(eid, _new_learning())
            runtime = self.runtime.get(eid)
            if runtime is None:
                restored = eid in self._owned_restored
                # A unit still unavailable at boot is assumed as we left it: reporting "on" later
                # is then no transition and keeps our run; one already "off" ends it.
                runtime = self.runtime[eid] = DeviceRuntime(
                    on if available else restored,
                    now,
                    now,
                    available=available,
                    owned_on=restored and (on or not available),
                    k=learned["k"],
                    k_n=learned["k_n"],
                    boot_until=now + VACATION_CATCH_UP_S,
                )
                if restored and on and eid in self._mold_restored:
                    # Seen running after the restart: the mold run goes on with its rooms and start.
                    rooms_before, since = self._mold_restored[eid]
                    runtime.on_wall = since
                    runtime.on_since = now - max(0.0, time() - since)
                    runtime.start_reason = "mold"
                    self._previous_requests[eid] = rooms_before
                    self._previous_kinds.update(dict.fromkeys(rooms_before, "mold"))
            if available and not runtime.available and not on:
                runtime.off_since = now
            was_available, runtime.available = runtime.available, available
            if available:
                runtime.boot_until = -math.inf
            tank = self.hass.states.get(config.get("tank_full_entity") or "")
            tank_full = tank is not None and tank.state == "on"
            # Switched on by hand between two polls: the ON is newer than our OFF, which was never seen.
            switched_on = (
                on
                and laundry is not None
                and runtime.observed_on
                and runtime.command is False
                and state.last_changed.timestamp() > time() - (now - runtime.command_at)
            )
            if available and (on != runtime.observed_on or switched_on):
                runtime.observed_on = on
                # The user stopping our run: respect it for a while. Ending their
                # own manual run hands control straight back; a full tank or a
                # device returning from unavailable is not the user.
                stopped_ours = (
                    not on and was_available and not tank_full and runtime.owned_on and runtime.command is not False
                )
                runtime.user_off_until = now + DEHUMIDIFIER_USER_OFF_MINUTES * 60 if stopped_ours else -math.inf
                if on:
                    self._today(eid)["cycles"] += 1
                    if runtime.command is not True:
                        runtime.start_reason = "manual"
                elif runtime.command is not False:
                    runtime.stop_reason = "tank_full" if tank_full else "user" if stopped_ours else "device"
                if stopped_ours and laundry is not None:
                    # The user ended the laundry run by hand: keep it off, but give back the mode and fan.
                    self._end_laundry(eid, restore=True)
                    laundry = None
                # A physical OFF ends our run. A later manual ON must not
                # inherit ownership or a still-pending OFF command.
                if not on or runtime.command is not True:
                    runtime.owned_on = False
                    runtime.command = None
                    runtime.command_at = -math.inf
                if on:
                    # A laundry run is RoomMind's also when switched on by hand: a later OFF by hand ends it.
                    runtime.owned_on = runtime.owned_on or laundry is not None
                    runtime.on_since = now
                    runtime.on_wall = time()
                else:
                    runtime.off_since = now
                    self.dirty = True
            if tank_full:
                # The tank sensor may report after the OFF: it was not the user.
                runtime.user_off_until = -math.inf
            effective_on = runtime.command if now - runtime.command_at < 60 else on
            manual_override = laundry is not None and effective_on and runtime.start_reason == "manual"
            window_open = raw_windows.get(owner, False)
            window: str | None = None
            if window_open is None:
                # Not known yet (startup): a unit that runs goes on, one that is off does not start.
                # No update(): the first real reading must still count as the first observation.
                if not effective_on or self._windows.is_paused(owner):
                    window = "window_unknown"
            elif self._windows.update(
                owner, window_open, room.get("window_open_delay", 0), room.get("window_close_delay", 0)
            ):
                if window_open:
                    window = "window_open"
                elif not manual_override:  # closed again: only the close delay still runs
                    window = "window_recovery"
            areas = served_areas(owner, config) & rooms.keys()
            humidity = humidities.get(owner)
            target = self._native_target(eid, 45.0) if len(areas) > 1 else None
            floor = max(45.0, target or 45.0)
            if len(areas) > 1 and humidity is not None:
                if humidity <= floor:
                    runtime.floor_paused = True
                elif humidity >= floor + 5:
                    runtime.floor_paused = False
            elif len(areas) <= 1:
                runtime.floor_paused = False
            reason = None
            if config.get("mode", "auto") == "manual" and laundry is None:
                runtime.owned_on = False
                runtime.command = None
                runtime.command_at = -math.inf
                reason = "manual"
            elif on and not runtime.owned_on and laundry is None:
                reason = "manual"
            elif (
                not settings.get("climate_control_active", True)
                or not room.get("climate_control_enabled", True)
                or room.get("is_outdoor", False)
            ):
                reason = "disabled"
            elif not available:
                reason = "unavailable"
            elif tank_full:
                reason = "tank_full"
            elif now < runtime.shed_until:
                reason = "power_shed"
            elif now < runtime.user_off_until:
                reason = "user_off"
            elif humidity is None and laundry is None:
                reason = "sensor"
            elif window:
                reason = window
            elif runtime.floor_paused and laundry is None:
                reason = "humidity_floor"
            elif not effective_on and now - runtime.off_since < config.get("min_off_minutes", 5) * 60:
                reason = "min_off"
            quiet = self._media_quiet(config, runtime, now)
            # Quiet as soon as any served room is in its night hours: the unit is heard there.
            night = any(night_phase(rooms[a], dt_util.now(), 0) == "night" for a in areas)
            fan = str(config.get("fan_entity") or "")
            fan_state = self.hass.states.get(fan) if fan.startswith(FAN_SELECTS) else None
            fan_now: str | None = None
            fan_options: list = []
            if fan_state is not None and fan_state.state not in ("unknown", "unavailable"):
                fan_now, fan_options = fan_state.state, fan_state.attributes.get("options") or []
            quiet_speed = any(o in QUIET_SPEEDS for o in fan_options)
            if available and (morning := self._morning.get(eid)) is not None:
                mode = state.attributes.get("mode")
                if not on or runtime.owned_on or mode not in (None, morning["quiet"], morning["mode"]):
                    del self._morning[eid]  # the run ended, was handed over or got another mode by hand
                elif not night and mode is not None and state.attributes.get("available_modes"):
                    self._restore[eid] = self._morning.pop(eid)  # fully read: the mode command can go out
            native_mode = self._native_mode(config, state, laundry is not None, night)
            # Without its mode list the unit is not fully read: no mode change to see.
            known = state is not None and state.attributes.get("available_modes")
            fan_mode = native_mode or (state.attributes.get("mode") if known else None)
            mode_changed = fan_mode is not None and fan_mode != runtime.fan_mode
            if mode_changed:
                runtime.fan_mode = fan_mode
            if not night or mode_changed:
                runtime.fan_tries = runtime.mode_tries = 0
            elif fan_now in QUIET_SPEEDS:
                runtime.fan_tries = 0
            if reason is None and night and fan and laundry is None:
                # No automatic night run that could stay loud: no quiet speed to choose, or the
                # select kept reading a loud speed. A laundry run was asked for, so it goes on.
                if not quiet_speed:
                    reason = "night_no_quiet_speed"
                elif runtime.fan_tries >= NIGHT_FAN_TRIES:
                    reason = "night_fan_stuck"
            elapsed = 0.0 if runtime.tick is None else min(max(now - runtime.tick, 0.0), STATS_MAX_STEP_S)
            if laundry is not None and not on and laundry.get("paused", 0.0) < MAX_LAUNDRY_PAUSE_S:
                # Paused (window, tank, power budget, unavailable): the laundry time stands still.
                before = laundry.get("paused", 0.0)
                laundry["until"] += elapsed
                laundry["paused"] = before + elapsed
                self.laundry_dirty |= int(before // 300) != int(laundry["paused"] // 300)  # persist every 5 min
            self._account(eid, runtime, config, on, night, elapsed, now)
            vacation: dict | None = None
            limits = {
                "start_rh": config.get("vacation_start_rh"),
                "max_minutes": config.get("vacation_max_minutes"),
                "times": config.get("vacation_times") or None,
            }
            if on_vacation and config.get("mode", "auto") != "manual" and any(v is not None for v in limits.values()):
                if limits["times"] and limits["start_rh"] is None:
                    limits["start_rh"] = MOLD_SURFACE_RH_EARLY  # where prevention starts a dedicated unit
                start, stop = limits["start_rh"], config.get("vacation_stop_rh")
                vacation = {
                    **limits,
                    "stop_rh": None if start is None else start - MOLD_HYSTERESIS if stop is None else stop,
                }
            if reason is None and laundry is None and vacation and vacation["max_minutes"] is not None:
                left = (vacation["max_minutes"] - self._today(eid)["run_min"]) * 60
                if effective_on:  # the minimum run goes first
                    spent = left <= 0 and now - runtime.on_since >= self._min_run_s(
                        config, runtime.start_reason == "mold"
                    )
                else:
                    spent = left < self._min_run_s(config, True)
                if spent:
                    reason = "vacation_limit"
            self.devices[eid] = {
                "entity_id": eid,
                "owner_area_id": owner,
                "served_area_ids": sorted(areas),
                "mode": config.get("mode", "auto"),
                "vacation": vacation,  # the device's own limits, while they apply
                "available": available,
                "state": state.state if state else "unavailable",
                "action": state.attributes.get("action") if available else None,
                "reason": reason,
                # Why a run goes on, shown as its reason once it is allowed to.
                "running_reason": "window_unknown"
                if window_open is None
                else "manual_override"
                if manual_override
                else None,
                "requesting_rooms": [],
                "requested": False,
                "commanded": None,
                "target_humidity": target,
                "humidity_floor": floor if len(areas) > 1 else None,
                "user_off_until": time() + runtime.user_off_until - now if reason == "user_off" else None,
                "night": night,
                "native_mode": native_mode,
                "laundry_until": laundry["until"] if laundry is not None else None,
                "overdry_until": None,
                "fan_speed": self._fan_speed(config),
                # No quiet speed to choose (no select, unreadable, or no low/lowest option).
                "night_fan_unavailable": night and not quiet_speed,
                # Running at night and the select does not (yet) read back a quiet speed.
                "night_fan_unverified": night and on and fan_now not in QUIET_SPEEDS,
                "quiet": quiet,
                "fan_cap": 0 if quiet else max_fan_level(config),
                "config": config,
            }
        # Restored ownership is valid only for the first reconciliation after boot.
        self._owned_restored.clear()
        self._mold_restored.clear()
        self._comfort.intersection_update(rooms)
        for area in set(self._mold_dry) - rooms.keys():
            del self._mold_dry[area]
        for owner in previous_owners - {d["owner_area_id"] for d in self.devices.values()}:
            self._windows.remove_room(owner)
        for eid in set(self.runtime) - self.devices.keys():
            self.runtime.pop(eid)
        for eid in set(self.learned) - self.devices.keys():
            self.learned.pop(eid)  # device no longer configured anywhere
            self.dirty = True
        for eid in set(self.laundry) - self.devices.keys():
            self._end_laundry(eid, restore=False)
        for eid in set(self._restore) - self.devices.keys():
            del self._restore[eid]
        for eid in set(self._morning) - self.devices.keys():
            del self._morning[eid]

    def sheddable(self) -> list[tuple[float, str]]:
        """Automatic runs RoomMind may switch off for a power overload now: (UTC start, entity).

        Reads the current HA state and laundry runs (call under ``lock``): the last cycle may be stale.
        """
        return [
            (self.runtime[eid].on_wall, eid)
            for eid, d in self.devices.items()
            if eid in self.runtime
            and self.runtime[eid].owned_on
            and self.runtime[eid].command is not False
            and getattr(self.hass.states.get(eid), "state", None) == "on"
            and eid not in self.laundry
            and d["mode"] != "manual"
        ]

    async def shed(self, entity_id: str, seconds: float) -> None:
        """Switch a run off for a power overload, within its minimum run, and keep it off for *seconds*."""
        runtime = self.runtime[entity_id]
        now = monotonic()
        await self.hass.services.async_call(
            entity_id.split(".", 1)[0],
            "turn_off",
            {"entity_id": entity_id},
            blocking=True,
            context=make_roommind_context(),
        )
        runtime.command = False
        runtime.command_at = now
        runtime.off_since = now  # min_off follows the hold
        runtime.shed_until = now + seconds
        runtime.stop_reason = "power_shed"

    def suppress_ac_dry(self, area_id: str) -> bool:
        """Only physical unavailability of every associated device permits fallback."""
        return any(
            area_id in d["served_area_ids"] and (d["available"] or d["reason"] in ("manual", "disabled"))
            for d in self.devices.values()
        )

    def collect(self, rooms: dict, humidities: dict, molds: dict) -> None:
        """Allocate each demand once; stable ordering makes overlaps deterministic."""
        season = current_season(self.hass)
        now = monotonic()
        self._vacation_wall_since = {
            (eid, area, start): self._vacation_wall_since.get((eid, area, start), now)
            for eid, d in self.devices.items()
            if (start := (d["vacation"] or {}).get("start_rh")) is not None
            for area in d["served_area_ids"]
            if ((molds.get(area) or (None, None))[1] or 0.0) >= start
        }
        cycles = {  # rooms each device with start times dries now
            eid: self._cycle_rooms(d, molds, now)
            for eid, d in self.devices.items()
            if (d["vacation"] or {}).get("times")
        }
        molds = {**molds, **self._cycle_targets(cycles, humidities, molds)}
        demanding: set[str] = set()  # rooms with a demand, also one the vacation limits ignore
        for area_id, room in sorted(rooms.items()):
            if room.get("is_outdoor") or not room.get("climate_control_enabled", True):
                self._comfort.discard(area_id)
                continue
            humidity = humidities.get(area_id)
            target = humidity_target(room, season)
            if humidity is None:
                self._comfort.discard(area_id)
                continue
            multiplier = {"comfort": 0.5, "balanced": 1.0, "energy": 1.5}.get(
                room.get("humidity_priority", "balanced"), 1.0
            )
            threshold = max(3.0, float(room.get("humidity_tolerance", 5) or 0) * multiplier)
            if target is None or humidity <= target + 2:
                self._comfort.discard(area_id)
            elif humidity >= target + threshold:
                self._comfort.add(area_id)
            mold = molds.get(area_id)
            serving = [d for d in self.devices.values() if area_id in d["served_area_ids"]]
            cycling = [d for d in serving if area_id in cycles.get(d["entity_id"], ())]
            mold_request = bool(cycling or (mold and mold[2] and mold[3] == "dehumidifier"))
            # Air already well below comfort: a still-humid wall must not over-dry the room.
            # Stop at -5; resume above -3, and only after the latch unless the wall is critical
            # or quiet hours are about to start.
            if mold_request and target is not None:
                risk, surface, _, _, wall_target = (*(mold or ()), None, None, None, None, None)[:5]
                floor = target - MOLD_OVERDRY_MARGIN
                if risk == MOLD_RISK_CRITICAL:
                    # A wall where mold grows outweighs comfort: dry to what the wall needs, never below 45 %.
                    floor = min(floor, max(MOLD_DEHUMIDIFY_MIN_RH, wall_target or MOLD_DEHUMIDIFY_MIN_RH))
                urgent = (
                    bool(cycling)  # its start times already space the runs
                    or risk == MOLD_RISK_CRITICAL
                    or (surface or 0.0) >= MOLD_OVERDRY_LATCH_MAX_SURFACE_RH
                    or night_phase(room, dt_util.now(), PREDRY_LEAD_MINUTES) == "pre_night"
                )
                if humidity <= floor:
                    self._mold_dry[area_id] = now + MOLD_OVERDRY_LATCH_S
                elif area_id in self._mold_dry and humidity > floor + 2 and (urgent or now >= self._mold_dry[area_id]):
                    del self._mold_dry[area_id]
                mold_request = area_id not in self._mold_dry
            elif now >= self._mold_dry.get(area_id, -math.inf):
                # Kept while it runs: prevention pausing (night, hold expiry) must not skip the wait.
                self._mold_dry.pop(area_id, None)
            demand = "mold" if mold_request else "comfort" if area_id in self._comfort else None
            if demand is None:
                continue
            demanding.add(area_id)
            allowed = [d for d in serving if self._vacation_allows(d, area_id, demand, mold, now)]
            if cycling and demand == "mold":
                allowed = cycling
            if serving and not allowed:
                continue
            self.requests[area_id] = demand
            # Quiet hours pause comfort only: the mold manager already decided
            # this wall needs drying, and a dehumidifier may run at night.
            candidates = [
                d
                for d in allowed
                if d["reason"] is None
                and (not d["night"] or demand == "mold")
                # A served room's open window makes its mold drying pointless (the host's own pauses the unit).
                and not (demand == "mold" and area_id != d["owner_area_id"] and self._window_blocks(area_id, d))
            ]
            candidates.sort(key=lambda d: (d["owner_area_id"] != area_id, d["state"] != "on", d["entity_id"]))
            if candidates:
                chosen = candidates[0]
                self.assignments[area_id] = chosen["entity_id"]
                chosen["requesting_rooms"].append(area_id)
                chosen["requested"] = True
        for d in self.devices.values():
            eid = d["entity_id"]
            runtime = self.runtime[eid]
            if d["laundry_until"] is not None and d["reason"] is None:
                d["requested"] = True  # laundry runs on its timer, not on a room's humidity
            # Between start times nothing asks, which says nothing of the user's OFF: it lasts its hour.
            if (
                d["reason"] == "user_off"
                and eid not in cycles
                and not any(
                    a in demanding or a in self.requests or humidities.get(a) is None for a in d["served_area_ids"]
                )
            ):
                # The demand the user switched off is over (a missing reading proves nothing):
                # resume automatic control next cycle.
                self.runtime[d["entity_id"]].user_off_until = -math.inf
            # Every room of the last cycle not asking now is re-checked, also while another room still asks.
            ended = [a for a in self._previous_requests.get(eid, []) if a not in self.assignments]
            invalid = {a: self._invalid(a, d, rooms, humidities, molds) for a in ended}
            over = eid in cycles and 0 < (self.learned[eid].get("cycle") or {}).get("until", 0) <= time()
            if d["reason"] is None:
                for area in ended:
                    if not over and invalid[area] is None and self._mold_held(d, runtime, area, molds, now):
                        self.requests[area] = "mold"
                        self.assignments[area] = eid
                        d["requesting_rooms"].append(area)
                        d["requested"] = True
                if not d["requested"]:
                    # A request that ended for safety stops the run at once, without its minimum run.
                    d["reason"] = next((reason for reason in invalid.values() if reason), None)
            if eid in cycles and not d["requested"]:
                self._skip_slot(d)
                if d["reason"] is None and (over or not self._running(d, runtime, now)):
                    d["reason"] = "vacation_schedule"
            if d["requested"]:
                level = 0
                for area in d["requesting_rooms"]:
                    mold = molds.get(area) or (None,) * 5
                    target = humidity_target(rooms[area], season) or 55.0
                    if self.requests[area] == "mold" and mold[4] is not None:
                        target = min(target, mold[4])
                    wall = (
                        2
                        if mold[0] == MOLD_RISK_CRITICAL
                        else int(mold[0] == MOLD_RISK_WARNING or (mold[1] or 0) >= MOLD_SURFACE_RH_EARLY)
                    )
                    level = max(
                        level, wall, fan_level(humidities[area] - target, self.runtime[d["entity_id"]].fan_level)
                    )
                self.runtime[d["entity_id"]].fan_level = min(level, max_fan_level(d["config"]))
            self._learn_and_forecast(d, rooms, humidities, molds, season)
            latched = [
                self._mold_dry[a]
                for a in d["served_area_ids"]
                if a in self._mold_dry and (molds.get(a) or (None,) * 3)[2]
            ]
            if latched and not d["requested"] and d["reason"] is None:
                # A mold request waits: the air is already at the over-dry floor.
                d["reason"] = "overdry"
                d["overdry_until"] = time() + max(latched) - now if max(latched) > now else None
            if d["night"] and not d["requested"] and d["reason"] is None:
                d["reason"] = "night"
            if len(d["served_area_ids"]) == 1:
                owner = d["owner_area_id"]
                target = humidity_target(rooms[owner], season) or 55.0
                mold = molds.get(owner)
                if self.requests.get(owner) == "mold" and mold and mold[4] is not None:
                    # The wall needs drier air than comfort asks for.
                    target = min(target, mold[4])
                d["target_humidity"] = self._native_target(d["entity_id"], target)
            if d["laundry_until"] is not None:
                d["target_humidity"] = self._native_target(d["entity_id"], 0.0)  # the device minimum: keep drying
            on = runtime.command if now - runtime.command_at < 60 else d["state"] == "on"
            mold_rooms = [a for a in d["requesting_rooms"] if self.requests.get(a) == "mold"]
            min_run = self._min_run_s(d["config"], bool(mold_rooms))
            ran = now - runtime.on_since
            min_off = float(d["config"].get("min_off_minutes", 5)) * 60
            d.update(
                mold_night=bool(mold_rooms) and d["night"],
                min_run_until=time() + min_run - ran if on and runtime.owned_on and ran < min_run else None,
                min_off_until=time() + min_off - (now - runtime.off_since) if d["reason"] == "min_off" else None,
                # Running long without bringing the wall below the start: shown, never answered with more fan.
                mold_persistent=bool(on)
                and ran >= MOLD_PREVENTION_INEFFECTIVE_RETRY_MINUTES * 60
                and any(((molds.get(a) or (None, None))[1] or 0.0) >= self._night_band[0] for a in mold_rooms),
                start_reason=runtime.start_reason,
                stop_reason=runtime.stop_reason,
                today=_rounded_day(self.learned[d["entity_id"]].get("today")),
                yesterday=_rounded_day(self.learned[d["entity_id"]].get("yesterday")),
            )

    def _vacation_allows(self, d: dict, area: str, demand: str, mold: tuple | None, now: float) -> bool:
        """During vacation a limited device only dries for mold, between its own start and stop."""
        if d["vacation"] is None:
            return True
        if demand != "mold" or d["vacation"]["times"]:  # start times: only _cycle_rooms asks
            return False
        start = d["vacation"]["start_rh"]
        if start is None:
            return True
        surface = (mold or (None, None))[1]
        if self._mold_running(d, self.runtime[d["entity_id"]], area, now):
            return surface is not None and surface > d["vacation"]["stop_rh"]
        since = self._vacation_wall_since.get((d["entity_id"], area, start))
        return since is not None and now - since >= self._sustained_s

    @staticmethod
    def _running(d: dict, runtime: DeviceRuntime, now: float) -> bool:
        """Whether RoomMind's own run is on, or was just switched on."""
        return bool(runtime.owned_on and (runtime.command if now - runtime.command_at < 60 else d["state"] == "on"))

    def _cycle_rooms(self, d: dict, molds: dict, now: float) -> set[str]:
        """Rooms a device with vacation start times dries now: at a start time, or while that run lasts.

        Any stop ends the cycle: what is left of it is lost, not caught up.
        """
        eid = d["entity_id"]
        runtime = self.runtime[eid]
        runtime.cycle_slot = None
        self._judge_slot(d, molds, now)
        cycle = self.learned[eid].get("cycle")
        if not d["available"]:
            return set()
        running = self._running(d, runtime, now)
        if cycle is not None:
            if running and d["state"] == "on" and not cycle["ran"]:
                cycle["ran"] = self.dirty = True
            if cycle["until"] and (not running or d["laundry_until"] is not None or d["reason"] == "tank_full"):
                cycle["until"] = 0.0
                self.dirty = True
        if not self._mold_allowed or d["laundry_until"] is not None:
            return set()
        walls = {a: (molds.get(a) or (None, None))[1] for a in d["served_area_ids"]}
        if running:
            if cycle is None or time() >= cycle["until"]:
                return set()
            return {a for a in cycle["rooms"] if (walls.get(a) or 0.0) > d["vacation"]["stop_rh"]}
        runtime.cycle_slot = self._due_slot(d)
        if runtime.cycle_slot is None or cycle is None:
            return set()
        return {a for a in cycle["rooms"] if (walls.get(a) or 0.0) > d["vacation"]["stop_rh"]}

    def _due_slot(self, d: dict) -> str | None:
        """The start time still to answer: not skipped, and no run for it that the unit confirmed."""
        slot = open_vacation_slot(d["vacation"]["times"])
        cycle = self.learned[d["entity_id"]].get("cycle") or {}
        return None if cycle.get("slot") == slot and cycle.get("ran") else slot

    def _in_cycle(self, d: dict, now: float) -> bool:
        """A run is on, or its unit dropped out and may come back to it."""
        cycle = self.learned[d["entity_id"]].get("cycle") or {}
        return self._running(d, self.runtime[d["entity_id"]], now) or (
            not d["available"] and cycle.get("until", 0) > time()
        )

    def _judge_slot(self, d: dict, molds: dict, now: float) -> None:
        """Decide each room once, at the start time or at its first reading after it.

        Saved, so a start that has to wait neither takes in a wall that rises meanwhile nor forgets one.
        """
        slot = self._due_slot(d)
        if slot is None or d["laundry_until"] is not None or self._in_cycle(d, now):
            return
        entry = self.learned[d["entity_id"]]
        cycle = entry.get("cycle")
        if cycle is None or cycle["slot"] != slot:
            cycle = entry["cycle"] = {"slot": slot, "until": 0.0, "rooms": [], "out": [], "ran": False}
            self.dirty = True
        for area in d["served_area_ids"]:
            mold = molds.get(area)
            if area in cycle["rooms"] or area in cycle["out"]:
                continue
            if self._mold_allowed and (mold is None or mold[1] is None or not _reliable(mold)):
                continue  # not known yet
            wet = self._mold_allowed and mold is not None and mold[1] >= d["vacation"]["start_rh"]
            cycle["rooms" if wet else "out"].append(area)
            self.dirty = True

    def _skip_slot(self, d: dict) -> None:
        """Give up a start time the unit could not answer, unless what is missing may still come in time."""
        eid = d["entity_id"]
        now = monotonic()
        slot = self._due_slot(d)
        cycle = self.learned[eid].get("cycle")
        if slot is None or cycle is None or cycle["slot"] != slot or self._in_cycle(d, now):
            return
        # Another reason hides these while the start waits: dry air, a served room's window
        for area in d["served_area_ids"]:
            dry = area in cycle["rooms"] and area in self._mold_dry
            if area not in cycle["out"] and (dry or (area != d["owner_area_id"] and self._windows_open.get(area))):
                cycle["rooms"] = [a for a in cycle["rooms"] if a != area]
                cycle["out"].append(area)
                self.dirty = True
        unknown = set(d["served_area_ids"]) - set(cycle["rooms"]) - set(cycle["out"])
        waits = (
            d["reason"] in VACATION_WAIT_REASONS
            or (d["reason"] == "unavailable" and now < self.runtime[eid].boot_until)
            or (d["reason"] is None and unknown)
        )
        # So may the host's window (with its delays), the full tank and the host's humidity floor
        tank = self.hass.states.get(d["config"].get("tank_full_entity") or "")
        blocked = (
            self._windows.is_paused(d["owner_area_id"])
            or (tank is not None and tank.state == "on")
            or self.runtime[eid].floor_paused
        )
        if waits and (cycle["rooms"] or unknown) and not blocked:
            return
        cycle["ran"] = self.dirty = True

    def _cycle_targets(self, cycles: dict, humidities: dict, molds: dict) -> dict:
        """Mold figures with the air humidity the wall needs, also where prevention itself does not ask yet.

        Without it the unit's own humidistat gets the comfort target and may idle through the cycle.
        """
        figures = {}
        for eid in cycles:
            stop = min(self.devices[eid]["vacation"]["stop_rh"], MOLD_SURFACE_RH_EARLY - MOLD_HYSTERESIS)
            for area in self.devices[eid]["served_area_ids"]:
                mold, rh = molds.get(area), humidities.get(area)
                if mold and mold[1] and rh is not None:
                    # At the same temperatures the wall's humidity follows the air's in proportion
                    needed = float(round(max(MOLD_DEHUMIDIFY_MIN_RH, rh * stop / mold[1])))
                    figures[area] = (*mold[:4], needed, *mold[5:])
        return figures

    def _window_blocks(self, area: str, d: dict) -> bool:
        """An open window blocks; an unknown one only blocks a new start."""
        window_open = self._windows_open.get(area, False)
        return bool(d["state"] != "on" if window_open is None else window_open)

    def _invalid(self, area: str, d: dict, rooms: dict, humidities: dict, molds: dict) -> str | None:
        """Why last cycle's request of *area* can no longer be trusted, None when it just ended."""
        room = rooms.get(area)
        if (
            room is None
            or area not in d["served_area_ids"]
            or room.get("is_outdoor")
            or not room.get("climate_control_enabled", True)
        ):
            return "disabled"
        if humidities.get(area) is None:
            return "sensor"
        if self._windows_open.get(area):
            return "window_open"
        if (
            self._previous_kinds.get(area) == "mold"
            and self._mold_allowed
            and (molds.get(area) or (None, None))[1] is None
        ):
            return "sensor"  # no wall estimate: the room temperature is missing
        return None

    @staticmethod
    def _min_run_s(config: dict, mold: bool) -> float:
        minutes = float(config.get("min_run_minutes", 5))
        return max(minutes, MOLD_DEHUMIDIFIER_MIN_RUN_MINUTES) * 60 if mold else minutes * 60

    def _mold_running(self, d: dict, runtime: DeviceRuntime, area: str, now: float) -> bool:
        """Whether RoomMind's own run was drying *area* against mold in the last cycle."""
        return (
            self._running(d, runtime, now)
            and self._previous_kinds.get(area) == "mold"
            and area in self._previous_requests.get(d["entity_id"], [])
        )

    def _mold_held(self, d: dict, runtime: DeviceRuntime, area: str, molds: dict, now: float) -> bool:
        """A mold run whose request just ended keeps its minimum run and, at night, the stop threshold."""
        if not self._mold_running(d, runtime, area, now) or not self._mold_allowed or area in self._mold_dry:
            return False
        surface = (molds.get(area) or (None, None))[1]
        vacation = d["vacation"] or {}
        stop = vacation.get("stop_rh")
        night_stop = self._night_band[1] if stop is None else stop
        return now - runtime.on_since < self._min_run_s(d["config"], True) or (
            d["night"] and not vacation.get("times") and surface is not None and surface > night_stop
        )

    def _area_target(self, area: str, rooms: dict, molds: dict, season: str | None) -> float:
        target = humidity_target(rooms[area], season) or 55.0
        mold = molds.get(area)
        if self.requests.get(area) == "mold" and mold and mold[4] is not None:
            target = min(target, mold[4])  # the wall needs drier air than comfort asks for
        return target

    def _area_goal(self, area: str, rooms: dict, molds: dict, season: str | None) -> float:
        """Humidity at which the run is expected to end: comfort demand stops 2 points above its target."""
        target = self._area_target(area, rooms, molds, season)
        return target if self.requests.get(area) == "mold" else target + COMFORT_STOP_MARGIN

    def _rate(self, d: dict, runtime: DeviceRuntime, area: str, level: int) -> tuple[float, bool]:
        """Drying rate of one served room: its own once learned, else a damped host rate."""
        if area == d["owner_area_id"]:
            return runtime.k[level], runtime.k_n[level] > 0
        own = self.learned[d["entity_id"]]["areas"].get(area)
        if own and own["k_n"][level] > 0:
            return own["k"][level], True
        return runtime.k[level] * SERVED_FACTOR, False

    def _learn(self, d: dict, runtime: DeviceRuntime, area: str, level: int, k: float) -> None:
        if area == d["owner_area_id"]:
            entry: dict[str, list] = {"k": runtime.k, "k_n": runtime.k_n}
        else:
            areas = self.learned[d["entity_id"]]["areas"]
            entry = areas.setdefault(area, {"k": [v * SERVED_FACTOR for v in runtime.k], "k_n": [0] * len(DEFAULT_K)})
        entry["k"][level] = k if entry["k_n"][level] == 0 else (1 - LEARN_ALPHA) * entry["k"][level] + LEARN_ALPHA * k
        entry["k_n"][level] += 1
        # Persist the first observation at once; later refinements ride the periodic save.
        self.dirty = self.dirty or entry["k_n"][level] == 1

    def _power_w(self, config: dict) -> float | None:
        """Measured draw from the optional power sensor, in W."""
        state = self.hass.states.get(str(config.get("power_entity") or ""))
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            watts = float(state.state)
        except ValueError:
            return None
        unit = state.attributes.get("unit_of_measurement")
        if unit not in ("W", "kW"):
            return None  # an energy (kWh) or unrelated sensor would make the forecast nonsense
        if unit == "kW":
            watts *= 1000
        return watts if math.isfinite(watts) and watts >= 0 else None

    def _learn_and_forecast(self, d: dict, rooms: dict, humidities: dict, molds: dict, season: str | None) -> None:
        """Learn each room's drying rate at the fan level in use, then predict time to target."""
        runtime = self.runtime[d["entity_id"]]
        entry = self.learned[d["entity_id"]]
        d.update(
            forecast_minutes=None,
            forecast_power_w=None,
            forecast_heat_c=None,
            forecast_learned=False,
            forecast_unreachable=False,
            measured_power_w=self._power_w(d["config"]),
        )
        speed = d["fan_speed"]
        if not d["config"].get("fan_entity"):
            level = 0  # one speed: a single bucket, not three that never get told apart
        else:
            planned = 0 if d["night"] else min(runtime.fan_level, d["fan_cap"])
            level = FAN_LEVELS.index(speed) if speed in FAN_LEVELS else planned
        d["learn_level"] = level
        # Forecast at the speed the unit is about to run at, not the one it still reads back.
        plan_level = 0 if not d["config"].get("fan_entity") or d["night"] else min(runtime.fan_level, d["fan_cap"])
        now = monotonic()
        # Evaporating laundry is not the room: no drying-rate learning or forecast during it.
        running = d["state"] == "on" and d["reason"] is None and d["requested"] and d["laundry_until"] is None
        for area in d["served_area_ids"]:
            rh = humidities.get(area)
            if not running or rh is None or not (area == d["owner_area_id"] or area in d["requesting_rooms"]):
                runtime.anchors.pop(area, None)
                continue
            anchor = runtime.anchors.get(area)
            if anchor is None or anchor[2] != level:
                runtime.anchors[area] = (rh, now, level)
            elif now - anchor[1] >= LEARN_WINDOW_S:
                k = observed_k(anchor[0], rh, (now - anchor[1]) / 3600)
                if k is not None:
                    self._learn(d, runtime, area, level, k)
                # No drop yet (1% sensor): let the window grow instead of biasing k upward.
                if k is not None or rh > anchor[0] or now - anchor[1] >= 6 * LEARN_WINDOW_S:
                    runtime.anchors[area] = (rh, now, level)
        self._track_run(d, runtime, entry, rooms, humidities, molds, season, plan_level, running, now)
        d["last_run"] = entry["runs"][-1] if entry["runs"] else None
        if d["reason"] is not None or not (d["requested"] or d["state"] == "on") or d["laundry_until"] is not None:
            return
        minutes: dict[str, float | None] = {}
        learned = True
        for area in d["served_area_ids"]:
            rh = humidities.get(area)
            if rh is None or area not in rooms:
                continue
            k, known = self._rate(d, runtime, area, plan_level)
            learned &= known
            minutes[area] = minutes_to_target(rh, self._area_goal(area, rooms, molds, season), k)
        power = float(d["config"].get("power_watts", 0) or 0)
        if d["state"] == "on" and d["measured_power_w"] is not None:
            power = d["measured_power_w"]
        own = minutes.get(d["owner_area_id"], 0.0)
        d.update(
            forecast_minutes=minutes,
            forecast_power_w=round(power) or None,
            # Drying releases the water's latent heat too; with no finite ETA show the steady state.
            forecast_heat_c=heat_gain_c(power * (1 + LATENT_HEAT_RATIO), own) if power and own != 0 else None,
            forecast_learned=learned and bool(minutes),
            forecast_unreachable=d["requested"] and any(minutes.get(a, 0.0) is None for a in d["requesting_rooms"]),
        )

    def _track_run(
        self,
        d: dict,
        runtime: DeviceRuntime,
        entry: dict,
        rooms: dict,
        humidities: dict,
        molds: dict,
        season: str | None,
        plan_level: int,
        running: bool,
        now: float,
    ) -> None:
        """Keep predicted-vs-actual minutes of the last completed drying run."""
        run = runtime.run
        if run is not None and run["quiet"] != d["quiet"]:
            # The fan limit changed: the old prediction no longer applies, time a new run from here.
            run = runtime.run = None
        if run is not None and (not running or run["area"] not in d["requesting_rooms"]):
            rh = humidities.get(run["area"])
            # Only a run whose own demand ended normally counts: a window, user-off or tank stop does not.
            if (
                d["reason"] is None and d["laundry_until"] is None and rh is not None and rh <= run["target"] + 2.0
            ):  # comfort stops 2 above target
                done = {"predicted": run["predicted"], "actual": round((now - run["start"]) / 60)}
                entry["runs"] = [*entry["runs"], done][-RUN_HISTORY:]
                self.dirty = True
            runtime.run = None
        if running and runtime.run is None:
            for area in sorted(d["requesting_rooms"]):
                rh = humidities.get(area)
                if rh is None or area not in rooms:
                    continue
                target = self._area_target(area, rooms, molds, season)
                goal = self._area_goal(area, rooms, molds, season)
                predicted = minutes_to_target(rh, goal, self._rate(d, runtime, area, plan_level)[0])
                if predicted:
                    runtime.run = {
                        "area": area,
                        "target": target,
                        "start": now,
                        "predicted": predicted,
                        "quiet": d["quiet"],
                    }
                    break

    def history_sample(self, area_id: str) -> dict:
        """Dehumidifier columns for the room history row; empty when the room has no unit."""
        for d in self.devices.values():
            if area_id in d["served_area_ids"]:
                return {
                    "dehumidifier_on": d["state"] == "on",
                    "dehumidifier_fan": d.get("learn_level") if d["state"] == "on" else None,
                    "dehumidifier_power_w": d.get("measured_power_w"),
                }
        return {}

    def _native_target(self, eid: str, target: float) -> float:
        state = self.hass.states.get(eid)
        if not eid.startswith("humidifier.") or state is None:
            return target
        minimum = valid_humidity(state.attributes.get("min_humidity")) or 0.0
        maximum = valid_humidity(state.attributes.get("max_humidity")) or 100.0
        configured_step = valid_humidity(state.attributes.get("target_humidity_step"))
        step = configured_step or 1.0
        if not configured_step and hasattr(self.hass, "data"):
            # HA's Midea integration does not expose the physical 5% setpoint step.
            # Sending 51% is acknowledged as 50%, causing a command every minute.
            entry = er.async_get(self.hass).async_get(eid)
            if entry is not None and entry.platform == "midea":
                # Round DOWN: mold prevention must not get a wetter target.
                step = 5.0
                return min(maximum, max(minimum, minimum + math.floor((target - minimum) / step) * step))
        return min(maximum, max(minimum, minimum + math.ceil((target - minimum) / step) * step))

    async def apply(self, budget: PowerBudgetManager) -> None:
        """Prioritize mold starts and isolate service failures per device."""
        ordered = sorted(
            self.devices.values(),
            key=lambda d: (not any(self.requests.get(a) == "mold" for a in d["requesting_rooms"]), d["entity_id"]),
        )
        for device in ordered:
            try:
                await self._apply_device(device, budget)
            except Exception:
                device["reason"] = "error"
                _LOGGER.exception("Dehumidifier '%s': command failed", device["entity_id"])

    async def _apply_device(self, device: dict, budget: PowerBudgetManager) -> None:
        reason = device["reason"]
        eid = device["entity_id"]
        if eid in self._restore and device["available"]:
            await self._restore_after_laundry(device, self.runtime[eid], self._restore[eid])
            del self._restore[eid]  # only once it worked: a failed call retries next cycle
            return
        runtime = self.runtime[eid]
        now = monotonic()
        if (
            reason == "disabled"
            and device["laundry_until"] is None
            and device["available"]
            and runtime.owned_on
            and runtime.command is not False
            and device["state"] == "on"
        ):
            # Automatic control switched off: stop our own run once, then hand the unit back.
            await self.hass.services.async_call(
                eid.split(".", 1)[0], "turn_off", {"entity_id": eid}, blocking=True, context=make_roommind_context()
            )
            runtime.command = False
            runtime.command_at = now
            runtime.off_since = now
            runtime.stop_reason = device["stop_reason"] = "disabled"
        if reason in ("manual", "disabled", "unavailable", "tank_full", "user_off"):
            return
        desired = device["requested"]
        pending = now - runtime.command_at < 60
        on = runtime.command if pending else device["state"] == "on"
        if (
            not desired
            and on
            and reason is None
            and now - runtime.on_since < device["config"].get("min_run_minutes", 5) * 60
        ):
            desired = True
            device["reason"] = "min_run"
        if desired and not budget.request_heat_pump(
            f"dehumidifier:{eid}", float(device["config"].get("power_watts", 0)), bool(on)
        ):
            device["reason"] = "power_budget"
            desired = False
        if desired and device["reason"] is None:
            device["reason"] = device["running_reason"]
        if desired and not on:
            budget.start(f"dehumidifier:{eid}")  # The start command follows
        domain = eid.split(".", 1)[0]
        if desired and domain == "humidifier":
            target = device["target_humidity"]
            state = self.hass.states.get(eid)
            if (
                target is not None
                and state is not None
                and valid_humidity(state.attributes.get("humidity")) != target
                and (runtime.target != target or now - runtime.target_at >= 60)
            ):
                await self.hass.services.async_call(
                    domain,
                    "set_humidity",
                    {"entity_id": eid, "humidity": target},
                    blocking=True,
                    context=make_roommind_context(),
                )
                runtime.target = target
                runtime.target_at = now
        laundry_night = device["laundry_until"] is not None and device["night"]
        if desired != on:
            await self.hass.services.async_call(
                domain,
                "turn_on" if desired else "turn_off",
                {"entity_id": eid},
                blocking=True,
                context=make_roommind_context(),
            )
            runtime.command = desired
            runtime.command_at = now
            if desired:
                runtime.start_reason = (
                    "laundry"
                    if device["laundry_until"] is not None
                    else "mold"
                    if any(self.requests.get(a) == "mold" for a in device["requesting_rooms"])
                    else "comfort"
                )
                runtime.stop_reason = None
                runtime.owned_on = True
                runtime.fan_sent = None
                runtime.mode_at = now
                runtime.on_since = now
                runtime.on_wall = time()
                if runtime.cycle_slot is not None and device["laundry_until"] is None:
                    minutes = float(device["config"].get("vacation_cycle_minutes") or DEFAULT_VACATION_CYCLE_MINUTES)
                    self.learned[eid]["cycle"] = {
                        "slot": runtime.cycle_slot,
                        "until": time() + max(minutes * 60, self._min_run_s(device["config"], True)),
                        "rooms": list(device["requesting_rooms"]),
                        "out": [a for a in device["served_area_ids"] if a not in device["requesting_rooms"]],
                        "ran": False,
                    }
                    self.dirty = True  # a restart must neither repeat the start time nor lose the end
                runtime.mode_tries += await self._apply_start_mode(device) and laundry_night
            else:
                runtime.stop_reason = device["reason"] or "demand_met"
                runtime.off_since = now
                self.dirty = True  # the day's minutes are a limit during vacation: a restart must not lose them
            device["start_reason"], device["stop_reason"] = runtime.start_reason, runtime.stop_reason
        # Only once the unit reports "on": Midea's fan write sends the whole cached
        # state, so right after turn_on it would switch the unit straight back off.
        if desired and device["state"] == "on":
            # Reconcile the configured native mode after startup, adoption or firmware reset.
            # Only owned automatic runs reach this path; manual/laundry runs returned above.
            if now - runtime.mode_at >= 60 and not (laundry_night and runtime.mode_tries >= NIGHT_FAN_TRIES):
                if await self._apply_start_mode(device):
                    runtime.mode_at = now
                    runtime.mode_tries += laundry_night
                    runtime.fan_sent = None
            await self._apply_fan(device, runtime, now)
        device["commanded"] = desired

    def _fan_speed(self, config: dict) -> str | None:
        fan = str(config.get("fan_entity") or "")
        state = self.hass.states.get(fan) if fan.startswith(FAN_SELECTS) else None
        return state.state if state is not None and state.state not in ("unknown", "unavailable") else None

    def _media_quiet(self, config: dict, runtime: DeviceRuntime, now: float) -> bool:
        """Whether the chosen media player limits the fan: it is on and not used for music."""
        player = str(config.get("quiet_media_player") or "")
        if not player or not config.get("fan_entity"):
            runtime.quiet_until = -math.inf
            return False
        state = self.hass.states.get(player)
        if (
            state is not None
            and state.state in ("on", "idle", "playing", "paused", "buffering")
            and state.attributes.get("media_content_type") != "music"
        ):
            runtime.quiet_until = now + QUIET_HOLD_S
        return now < runtime.quiet_until

    def adopt(self, entity_id: str) -> bool:
        """Hand a device the user switched on over to RoomMind's automatic control."""
        device = self.devices.get(entity_id)
        runtime = self.runtime.get(entity_id)
        if device is None or runtime is None or device["reason"] != "manual" or device["mode"] == "manual":
            return False
        runtime.owned_on = True
        runtime.mode_at = -math.inf
        runtime.fan_sent = None
        return True

    async def _apply_fan(self, device: dict, runtime: DeviceRuntime, now: float) -> None:
        """Quiet fan at night, by day sized to the humidity gap and wall risk, via the fan select."""
        fan = str(device["config"].get("fan_entity") or "")
        state = self.hass.states.get(fan) if fan.startswith(FAN_SELECTS) else None
        laundry = device["laundry_until"] is not None
        laundry_mode = device["config"].get("laundry_mode")
        if laundry and device["night"] and device["native_mode"] not in (None, laundry_mode):
            unit = self.hass.states.get(device["entity_id"])
            if unit is not None and unit.attributes.get("mode") == laundry_mode:
                return  # still in the laundry mode, which may lock the fan: the quiet mode comes first
        # A laundry run is the user's explicit choice: its own speed, also with media on, but quiet at night.
        cap = FAN_LEVELS.index(device["config"].get("laundry_fan_speed", "high")) if laundry else device["fan_cap"]
        night = device["night"]
        level = 0 if night else cap if laundry else min(runtime.fan_level, cap)
        speed = FAN_NIGHT if night else FAN_LEVELS[level]
        options = state.attributes.get("options") or [] if state is not None else []
        # Some dehumidifiers expose a speed below low. Prefer it at night only.
        if night and "lowest" in options:
            speed = "lowest"
        # With an explicit cap, try a supported lower speed, never a higher one.
        if cap < len(FAN_LEVELS) - 1 and speed not in options:
            speed = next((candidate for candidate in reversed(FAN_LEVELS[: level + 1]) if candidate in options), speed)
        above_cap = (
            state is not None
            and (state.state == "auto" or (state.state in FAN_LEVELS and FAN_LEVELS.index(state.state) > cap))
            and cap < len(FAN_LEVELS) - 1
        )
        # A new media limit does not wait for the spacing; repeats of the same command do.
        new_limit = device["quiet"] and not laundry and runtime.fan_sent is not None and runtime.fan_sent[0] != speed
        # A loud speed at night is lowered at once, then retried 60 s apart a few times.
        loud_at_night = night and state is not None and state.state not in QUIET_SPEEDS
        if (
            state is None
            or state.state == speed
            or speed not in (state.attributes.get("options") or [])
            or (loud_at_night and runtime.fan_tries >= NIGHT_FAN_TRIES)
            or (now - runtime.fan_at < 60 and not new_limit and not (loud_at_night and runtime.fan_tries == 0))
            # Midea reads "auto" back as "high": don't resend while the readback is what we got last time.
            or (not above_cap and not loud_at_night and runtime.fan_sent == (speed, state.state))
        ):
            return
        runtime.fan_at = now
        runtime.fan_tries += loud_at_night
        await self.hass.services.async_call(
            fan.split(".", 1)[0],
            "select_option",
            {"entity_id": fan, "option": speed},
            blocking=True,
            context=make_roommind_context(),
        )
        after = self.hass.states.get(fan)
        runtime.fan_sent = (speed, after.state if after is not None else state.state)

    def _quiet_mode(self, config: dict, available: list, mode: str | None) -> str | None:
        """Mode to use at night instead of *mode*, None when *mode* is fine or there is no other.

        The laundry mode may lock the fan on high (Midea ``clothes_dry``): the start mode, or else
        the device's manual mode, takes the quiet speed. The fan select's state plays no part: a
        dropout must not change the mode.
        """
        if not config.get("fan_entity") or mode is None or mode != config.get("laundry_mode"):
            return None
        manual = next((m for m in available if m.lower() == "manual"), None)
        return next((m for m in (config.get("start_mode"), manual) if m in available and m != mode), None)

    def _native_mode(self, config: dict, state: Any, laundry: bool, night: bool) -> str | None:
        """Supported native mode for a RoomMind-owned run; None keeps the current one."""
        if state is None or not config["entity_id"].startswith("humidifier."):
            return None
        available = state.attributes.get("available_modes") or []
        mode = config.get("laundry_mode" if laundry else "start_mode")
        mode = mode if mode in available else None
        quiet = self._quiet_mode(config, available, mode or state.attributes.get("mode")) if night else None
        return quiet or mode

    async def _apply_start_mode(self, device: dict) -> bool:
        """Apply the native mode of a RoomMind-owned run. Return whether a command was sent."""
        mode = device["native_mode"]
        eid = device["entity_id"]
        state = self.hass.states.get(eid)
        if mode is None or state is None or state.attributes.get("mode") == mode:
            return False
        await self.hass.services.async_call(
            "humidifier",
            "set_mode",
            {"entity_id": eid, "mode": mode},
            blocking=True,
            context=make_roommind_context(),
        )
        return True

    async def _restore_after_laundry(self, device: dict, runtime: DeviceRuntime, previous: dict) -> None:
        """Put the unit back as it was before the laundry run: mode and fan first, then on/off."""
        eid = device["entity_id"]
        state = self.hass.states.get(eid)
        mode = previous.get("mode")
        if device["night"] and state is not None:
            quiet = self._quiet_mode(device["config"], state.attributes.get("available_modes") or [], mode)
            if quiet and previous.get("on") and not previous.get("owned"):
                self._morning[eid] = {**previous, "fan": None, "quiet": quiet}  # the user's own run
            mode = quiet or mode
        if (
            mode
            and eid.startswith("humidifier.")
            and state is not None
            and state.attributes.get("mode") != mode
            and mode in (state.attributes.get("available_modes") or [])
        ):
            await self.hass.services.async_call(
                "humidifier",
                "set_mode",
                {"entity_id": eid, "mode": mode},
                blocking=True,
                context=make_roommind_context(),
            )
        fan = str(device["config"].get("fan_entity") or "")
        fan_state = self.hass.states.get(fan) if fan.startswith(FAN_SELECTS) else None
        if (
            previous.get("fan")
            and not device["night"]  # at night the quiet speed is applied below instead
            and fan_state is not None
            and fan_state.state != previous["fan"]
            and previous["fan"] in (fan_state.attributes.get("options") or [])
        ):
            await self.hass.services.async_call(
                fan.split(".", 1)[0],
                "select_option",
                {"entity_id": fan, "option": previous["fan"]},
                blocking=True,
                context=make_roommind_context(),
            )
        now = monotonic()
        runtime.mode_at = now  # do not re-apply the automatic start mode right over the restored one
        runtime.fan_sent = None
        is_on = runtime.command if now - runtime.command_at < 60 else device["state"] == "on"
        # A demand admitted this cycle takes the running unit over: no OFF, no min_off before it.
        takeover = bool(is_on and device["requested"] and device["reason"] is None and not previous.get("on"))
        if not previous.get("on") and is_on and not takeover:
            await self.hass.services.async_call(
                eid.split(".", 1)[0], "turn_off", {"entity_id": eid}, blocking=True, context=make_roommind_context()
            )
            runtime.command = False
            runtime.command_at = now
            runtime.off_since = now
            runtime.stop_reason = "laundry_end"
        # A manual run before the laundry is the user's again; an automatic one stays RoomMind's.
        runtime.owned_on = bool(previous.get("on") and previous.get("owned")) or takeover
        if takeover:
            mold = any(self.requests.get(a) == "mold" for a in device["requesting_rooms"])
            runtime.start_reason = device["start_reason"] = "mold" if mold else "comfort"
        device["commanded"] = bool(previous.get("on")) or takeover
        if device["night"] and runtime.owned_on and device["state"] == "on":
            await self._apply_fan(device, runtime, now)  # the quiet speed now, not one cycle later

    def room_status(self, area_id: str) -> dict:
        """Public data never confuses a command with an observed action."""
        devices = [
            {
                k: v
                for k, v in d.items()
                if k not in ("config", "night", "learn_level", "fan_cap", "running_reason", "native_mode")
            }
            for d in self.devices.values()
            if area_id in d["served_area_ids"]
        ]
        for device in devices:
            device["pending_rooms"] = sorted(a for a in self.requests if a in device["served_area_ids"])
        return {
            "devices": devices,
            "request": self.requests.get(area_id),
            "assigned_entity_id": self.assignments.get(area_id),
        }

    async def release(self, old: dict | None, new: dict | None, enabled: bool, *, keep_learned: bool = False) -> None:
        """Stop only our own run before a registration is removed/replaced.

        ``keep_learned``: the registration stays (its room rests, #494): the learned drying
        rate is kept for when the room runs again.
        """
        if old and new and old["entity_id"] == new["entity_id"] and new.get("mode", "auto") == "manual":
            self.runtime.pop(old["entity_id"], None)
        if (
            not old
            or not enabled
            or old.get("mode", "auto") == "manual"
            or old.get("entity_id") == (new or {}).get("entity_id")
        ):
            return
        eid = old["entity_id"]
        state = self.hass.states.get(eid)
        runtime = self.runtime.get(eid)
        if (
            runtime is not None
            and runtime.owned_on
            and (state is not None and state.state == "on" or runtime.command is True)
        ):
            await self.hass.services.async_call(
                eid.split(".")[0], "turn_off", {"entity_id": eid}, blocking=True, context=make_roommind_context()
            )
        self.runtime.pop(eid, None)
        if not keep_learned:
            self.learned.pop(eid, None)
