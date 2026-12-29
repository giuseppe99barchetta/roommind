"""Central boiler control with a fail-closed hydraulic safety state machine."""

from __future__ import annotations

import logging
from enum import StrEnum
from time import monotonic
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import make_roommind_context
from ..control.direct_valve import BOILER_VALVE_OPEN_PERCENT, async_release_valve, held_opening, read_percent
from ..utils.climate_commands import async_climate_call
from ..utils.device_utils import ValveEntities

_LOGGER = logging.getLogger(__name__)

FAULT_NOTIFICATION_ID = "roommind_boiler_fault"
UNCONFIRMED_NOTIFICATION_ID = "roommind_boiler_unconfirmed"

# Defaults for the settings below. Minimum demand 1 keeps the historic
# behaviour; the run/off guards prevent the 30-second boiler cycles that a
# single noisy room (or a lost bypass) could otherwise cause.
DEFAULT_BOILER_MIN_DEMAND_ROOMS = 1
# The quorum counts radiator valves by default: a room with two radiators
# asking for heat weighs as much as two single-radiator rooms.
DEFAULT_BOILER_DEMAND_UNIT = "valves"
DEFAULT_BOILER_MIN_RUN_MINUTES = 5.0
DEFAULT_BOILER_MIN_OFF_MINUTES = 3.0
DEFAULT_BOILER_FAULT_RETRY_MINUTES = 5.0
# A room that has been asking for radiator heat this long starts the boiler
# on its own, so a quorum can never leave a radiator-only room cold forever.
# 0 disables the escape (strict quorum).
DEFAULT_BOILER_MAX_WAIT_MINUTES = 120.0
# Valves that must be open before the boiler starts and while it runs: the
# bypass and one radiator. Separate from the quorum, which counts requests.
# 1 leaves only the bypass confirmation.
DEFAULT_BOILER_MIN_OPEN_VALVES = 2
# shortcut: fixed threshold, make it a setting if a valve needs more travel to let water through
MIN_OPEN_PERCENT = BOILER_VALVE_OPEN_PERCENT
# Valve states in which the valve itself decides, or may decide, how far it opens
SMART_CONTROL_STATES = frozenset({"smart_control", "smart_control_unknown"})
# How long the thermostat may take to show the boiler as on after the command.
BOILER_REPORT_GRACE_SECONDS = 90.0
# shortcut: fixed values, make them settings if a thermostat idles longer in normal use. A thermostat
# still idle this long, this far below its setpoint, is not modulating: it is stuck.
BOILER_IDLE_SECONDS = 300.0
BOILER_IDLE_MARGIN = 1.0
# A support valve that did not open, or stopped confirming, is left alone this long: every try costs battery.
SUPPORT_PAUSE_SECONDS = 3600.0
# States in which a support valve may (still) help
SUPPORT_USABLE_STATES = frozenset({"ready", "opening", "open", "closing"})


class BoilerState(StrEnum):
    OFF = "off"
    PREOPENING = "preopening"
    ON = "on"
    POSTSTOP = "poststop"
    FAULT = "fault"


def bypass_entities(settings: dict) -> set[str]:
    """Bypass TRVs owned exclusively by the boiler manager (empty without a boiler)."""
    if not settings.get("boiler_entity"):
        return set()
    return {e for e in settings.get("hydraulic_bypass_entities", []) if e}


class BoilerManager:
    """Enforce: an enabled boiler always has a verified hydraulic path.

    Delays are state timestamps rather than sleeps, keeping the HA event loop
    responsive and making restart recovery conservative.

    The boiler starts only when at least ``boiler_min_demand_rooms`` rooms ask
    for radiator heat; once running it keeps going while any room still asks
    (start quorum, continue on any demand). Whatever the demand, at least
    ``boiler_min_open_valves`` valves must be open, a bypass and another valve
    among them, both to start and to keep running. The bypass valves belong to this
    manager alone: room control never writes them while a boiler is configured.

    Support valves are radiators the user allows this manager to open, up to a room
    temperature, when a room has waited ``boiler_max_wait_minutes`` and too few valves can
    open. They count like any other valve and loosen no check. Until they are closed again
    they belong to this manager as well.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.state = BoilerState.OFF
        self._state_since = monotonic()
        self._on_since: float | None = None
        self._off_since: float | None = None
        # Reported off without interruption since: the minimum off time after a restart,
        # when the real stop time is unknown. Never drives post-circulation.
        self._off_seen_since: float | None = None
        self._off_seen_key: object = None
        self.demand_rooms: set[str] = set()
        self.demand_count = 0
        self.path_safe = False
        self.fault_reason: str | None = None
        self._last_bypass_command: dict[str, float] = {}
        self._last_lock_command: dict[str, float] = {}
        # Bypasses of the last cycle, and valves that stopped being one whose child lock
        # RoomMind still has to hand back (retried until the switch reports off)
        self._known_bypasses: set[str] | None = None
        self._former_bypasses: set[str] = set()
        # After start-up or a fault the bypass may have been left open by
        # whoever controlled it before. Release it once when idle.
        self._bypass_released = False
        # Bypasses already idled in the current release, so a pending release
        # (another bypass unavailable or failed) does not re-send OFF each tick.
        self._released_bypasses: set[str] = set()
        # A failed OFF command while faulted must be retried every tick: the
        # boiler could still be firing without a verified hydraulic path.
        self._shutdown_pending = False
        self._demand_since: dict[str, float] = {}
        # OFF was sent, but the boiler has not been seen off since
        self._off_pending = False
        # The boiler has been seen on since this run started
        self._seen_on = False
        # Turned off outside RoomMind: no new start until every request has ended
        self._manual_off = False
        # Unreadable during this run and not seen on since: an "off" now is its restart
        self._dropped = False
        # Commanded on but idle although it should heat: since when, whether this demand already
        # had its restart, and whether that did not help
        self._idle_since: float | None = None
        self._idle_restarted = False
        self.stuck = False
        self._boiler_entity = ""
        self._room_valves: dict[str, list[str]] = {}
        self._valve_entities: dict[str, ValveEntities] = {}
        self.min_open_valves = DEFAULT_BOILER_MIN_OPEN_VALVES
        self.valve_status: dict[str, str] = {}
        self.valves_ok = False
        self.bypass_acknowledged = False
        self.blocked_reason: str | None = None
        self._radiator_watts: dict[str, float] = {}
        self.min_radiator_watts = 0.0
        self.radiator_watts = 0.0
        # Why radiators asking for heat get no hot water now, None when they do (or none ask)
        self.wait_reason: str | None = None
        # Monotonic deadlines of the current state, for the countdowns in the diagnostics
        self._start_at: float | None = None
        self._fault_at: float | None = None
        self._retry_at: float | None = None
        # Support valves: those allowed (in order of preference, with why the room cannot lend it),
        # held open for the boiler, being closed (time of the last OFF), and left alone until
        self._support_candidates: dict[str, str | None] = {}
        self._support: set[str] = set()
        self._support_closing: dict[str, float | None] = {}
        self._support_paused: dict[str, float] = {}
        # Those a start or run may count on now, and those the next start opens
        self._support_usable: set[str] = set()
        self._support_planned: list[str] = []
        # A held valve must close, but the running boiler needs it: stop after the minimum run
        self._support_over = False
        self._support_at: float | None = None
        # Settings of the last cycle: a removed boiler is stopped with them while a support valve is open
        self._settings: dict = {}
        # Valves whose room asks for heat: still held here until that room really drives them
        self._support_handed: set[str] = set()
        # The boiler reported off after the last command sent to it; whether it was unreadable before that
        self._stop_confirmed = False
        self._stop_unseen = False
        self._unconfirmed_notified = False

    @property
    def open_valves(self) -> set[str]:
        """Valves that count as open (each entity once, bypass or not)."""
        return {eid for eid, status in self.valve_status.items() if status == "open"}

    @property
    def support_valves(self) -> set[str]:
        """Support valves this manager opened and neither saw closed again nor gave to their room."""
        return self._support | set(self._support_closing) | self._support_handed

    def owned_valves(self, settings: dict) -> set[str]:
        """Valves room control must not write: the bypasses and the support valves."""
        bypasses = bypass_entities(settings)
        if self._finishing_run(settings):
            bypasses |= bypass_entities(self._settings)
        return bypasses | self.support_valves

    def hand_over(self, settings: dict, valves: set[str]) -> None:
        """Let a room that heats with these valves in this very cycle drive them from now on."""
        if self.heat_available and not self._finishing_run(settings):
            self._support_handed -= {eid for eid in valves if self._available(self.hass, eid)}

    def _finishing_run(self, settings: dict) -> bool:
        """Whether the boiler taken out of the settings still has to stop before its support valves close.

        One that is offline may still burn: until it reports off, its valves and settings stay.
        """
        return bool(
            self.support_valves
            and self._boiler_entity
            and (settings.get("boiler_entity") or "") != self._boiler_entity
            and (
                self.state != BoilerState.OFF
                or not self._stop_confirmed
                or self._cooling_down(monotonic(), float(self._settings.get("boiler_shutdown_delay_seconds", 60)))
            )
        )

    @property
    def reported_on(self) -> bool | None:
        """Whether the boiler entity reports on, None while it is unavailable."""
        return self._boiler_running()

    @property
    def manual_off(self) -> bool:
        """Whether it was turned off outside RoomMind and waits for new requests."""
        return self._manual_off

    def diagnostics(self) -> dict[str, Any]:
        """Requests, open valves and why the other valves do not count."""
        now = monotonic()
        requested = sorted({eid for room in self.demand_rooms for eid in self._room_valves.get(room, [])})
        opened = self.open_valves

        def left(at: float | None) -> int | None:
            return None if at is None else max(0, round(at - now))

        return {
            "state": self.state.value,
            "wait_reason": self.wait_reason,
            "requested_valves": requested,
            "commanded_openings": {
                eid: round(pct * 100) for eid in requested if (pct := held_opening(eid)) is not None
            },
            "confirmed_valves": sorted(opened),
            "pending_valves": {eid: self.valve_status.get(eid, "unknown") for eid in requested if eid not in opened},
            # Earliest start: firing also needs the valves, the bypass and the minimum off time
            "start_in_seconds": left(self._start_at) if self.state == BoilerState.PREOPENING else None,
            "fault_in_seconds": left(self._fault_at) if self.state == BoilerState.PREOPENING else None,
            "retry_in_seconds": left(self._retry_at) if self.state == BoilerState.FAULT else None,
            "boiler_reported_on": self._boiler_running(),
            "boiler_hvac_action": self._boiler_attributes().get("hvac_action"),
            "stuck": self.stuck,
            "demand_rooms": sorted(self.demand_rooms),
            "demand_count": self.demand_count,
            "open_valves": len(self.open_valves),
            "min_open_valves": self.min_open_valves,
            "valves_ok": self.valves_ok,
            "radiator_watts": round(self.radiator_watts),
            "min_radiator_watts": round(self.min_radiator_watts),
            "bypass_acknowledged": self.bypass_acknowledged,
            "blocked_reason": self.blocked_reason,
            # Active fault only; the last one stays readable after a retry
            "fault_reason": self.fault_reason if self.state == BoilerState.FAULT else None,
            "last_fault_reason": self.fault_reason,
            "valves": dict(self.valve_status),
            "support_open": sorted(self._support),
            # Every valve the user allowed, with why it cannot help
            "support_candidates": {
                eid: self._support_state(eid, now) for eid in [*self._support_candidates, *sorted(self.support_valves)]
            },
            "support_in_seconds": left(self._support_at),
        }

    def radiators_must_stay(self, area_id: str, min_run_seconds: float) -> bool:
        """Whether closing this room's radiators now would cut a starting or young boiler run short.

        Closing the last open valve stops the boiler (hydraulic guard): that was a 2-minute run.
        """
        if self.state == BoilerState.PREOPENING:
            return area_id in self.demand_rooms
        if self.state == BoilerState.ON:
            return self._on_since is None or monotonic() - self._on_since < min_run_seconds
        return False

    @property
    def heat_available(self) -> bool:
        """True while radiators can actually receive hot water (or are about to)."""
        return self.state in (BoilerState.PREOPENING, BoilerState.ON)

    def _bypass_confirmed(self, entity_id: str, target: float) -> bool:
        """Check HA's *reported* heat mode and setpoint, not command success.

        A climate TRV does not expose physical valve travel. This is an
        acknowledgement interlock, not proof of the hydraulic opening.
        """
        state = self.hass.states.get(entity_id)
        if not state or state.state != "heat":
            return False
        try:
            return abs(float(state.attributes.get("temperature")) - target) <= 0.5
        except (TypeError, ValueError, AttributeError):
            return False

    @staticmethod
    def _available(hass: HomeAssistant, entity_id: str) -> bool:
        st = hass.states.get(entity_id)
        return bool(st and st.state not in ("unknown", "unavailable"))

    def _boiler_running(self) -> bool | None:
        """Whether the boiler entity reports on, None while it is unavailable."""
        if not self._boiler_entity or not self._available(self.hass, self._boiler_entity):
            return None
        return bool(self.hass.states.get(self._boiler_entity).state != "off")

    def _boiler_attributes(self) -> Any:
        state = self.hass.states.get(self._boiler_entity) if self._boiler_entity else None
        return state.attributes if state is not None else {}

    def _idle_too_long(self, now: float) -> bool:
        """Whether the thermostat has been idle too long although its setpoint asks for heat.

        "on" is only the command. Without hvac_action or temperatures (a switch) nothing can be told,
        and idle at the setpoint is normal.
        """
        attributes = self._boiler_attributes()
        action = attributes.get("hvac_action")
        try:
            gap = float(attributes.get("temperature")) - float(attributes.get("current_temperature"))
        except (TypeError, ValueError):
            gap = 0.0
        if not (self._boiler_running() and action == "idle" and gap >= BOILER_IDLE_MARGIN):
            self._idle_since = None
            return False
        if self._idle_since is None:
            self._idle_since = now
        return now - self._idle_since >= BOILER_IDLE_SECONDS

    def _valve_state(self, entity_id: str) -> str:
        """ "open", or why the valve does not count as open.

        TRVs rarely report where the valve really is. The SONOFF TRVZB has no such value:
        its opening and closing degrees are settings, and hvac_action can say heating with an
        opening degree of 0, or idle while both degrees hold the valve open. So both are
        checked and any doubt counts as closed. It is still the device's word, not a
        measurement of the water flow.
        """
        if not self._available(self.hass, entity_id):
            return "unavailable"
        smart = self._smart_control_state(entity_id)
        if smart is not None:
            return smart
        state = self.hass.states.get(entity_id)
        pair = self._valve_entities.get(entity_id)
        if pair is not None:
            opening_eid: str | None = pair.opening
        else:
            opening_eid = next(
                (
                    e.entity_id
                    for e in self._sibling_entities(entity_id)
                    if e.domain == "number" and "valve_opening_degree" in f"{e.unique_id} {e.entity_id}"
                ),
                None,
            )
        opening = 100.0 if opening_eid is None else read_percent(self.hass, opening_eid)
        if opening is None:
            return "position_unknown"
        if opening < MIN_OPEN_PERCENT:
            return "opening_limited"
        if state.state == "off":
            return "off"
        if pair is not None:
            resting = read_percent(self.hass, pair.closing)
            if resting is None:
                return "position_unknown"
            if not pair.idle_opening:
                resting = 100.0 - resting
            if resting >= MIN_OPEN_PERCENT:
                return "open"  # open whatever the TRV's own controller decides
        action = state.attributes.get("hvac_action")
        if action is None:
            return "no_feedback"
        return "open" if action == "heating" else "not_heating"

    def _smart_control_state(self, entity_id: str) -> str | None:
        """Why the TRV's own opening control rules it out, None when it is off or the TRV has none.

        With smart temperature control on, the SONOFF TRVZB chooses its opening itself
        (Zigbee2MQTT: the opening degree is unavailable), so neither the degrees nor
        hvac_action show how far it is open. A switch without a usable state, even a disabled one, may be on.
        """
        for entry in self._sibling_entities(entity_id, include_disabled=True):
            if entry.domain != "switch" or "smart_temperature_control" not in (
                f"{entry.unique_id} {entry.translation_key} {entry.entity_id}"
            ):
                continue
            state = self.hass.states.get(entry.entity_id)
            if state is None or state.state != "off":
                return "smart_control" if state is not None and state.state == "on" else "smart_control_unknown"
        return None

    def _check_valves(self, settings: dict) -> None:
        bypasses = bypass_entities(settings)
        self.min_open_valves = max(1, int(settings.get("boiler_min_open_valves", DEFAULT_BOILER_MIN_OPEN_VALVES)))
        valves = bypasses.union(self.support_valves, *self._room_valves.values())
        self.valve_status = {eid: self._valve_state(eid) for eid in sorted(valves)}
        self.valves_ok = self._path_open(self.open_valves - set(self._support_closing), bypasses)

    def _path_open(self, opened: set[str], bypasses: set[str]) -> bool:
        """Whether these valves meet the minimum, a bypass and another valve among them."""
        return self.min_open_valves <= 1 or (
            len(opened) >= self.min_open_valves and bool(opened & bypasses) and bool(opened - bypasses)
        )

    def _asking_valves(self) -> set[str]:
        return {eid for room in self.demand_rooms for eid in self._room_valves.get(room, [])}

    def _can_open(self, entity_id: str) -> bool:
        """Whether this valve could open and then count, as far as its present state tells."""
        status = self.valve_status.get(entity_id)
        # RoomMind moves the degrees of a valve it controls directly; any other limit stays as it is
        return status != "unavailable" and (
            entity_id in self._valve_entities or status not in ("opening_limited", "position_unknown", "no_feedback")
        )

    def _start_valves(self, settings: dict) -> set[str]:
        """Valves that a start could use: those open now, bypasses, those of asking rooms and the support."""
        bypasses = bypass_entities(settings)
        usable = {eid for eid in self._asking_valves() if self._can_open(eid)}
        # RoomMind cannot turn smart control off, so such a valve never counts, bypass or not
        smart = {eid for eid, status in self.valve_status.items() if status in SMART_CONTROL_STATES}
        opened = self.open_valves - self.support_valves  # these count only while their room allows it
        return (opened | bypasses | usable | self._support_usable) - smart

    def _enough_valves_can_open(self, settings: dict) -> bool:
        """Whether a start could meet the minimum number of open valves."""
        bypasses = bypass_entities(settings)
        if self.min_open_valves <= 1 or not bypasses:
            return True  # a missing bypass is reported as a fault
        candidates = self._start_valves(settings)
        return len(candidates) >= self.min_open_valves and bool(candidates & bypasses) and bool(candidates - bypasses)

    def _check_radiator_power(self, settings: dict) -> bool:
        """Whether the radiators that a start could use take enough power, each counted once.

        This avoids short runs. It is no safety check and never replaces the open valves.
        A radiator without a set power counts as 0 W.
        """
        self.min_radiator_watts = max(0.0, float(settings.get("boiler_min_radiator_watts", 0) or 0))
        self.radiator_watts = sum(
            self._radiator_watts.get(eid, 0.0)
            for eid in self._start_valves(settings)
            if self.valve_status.get(eid) != "unavailable"
        )
        return self.radiator_watts >= self.min_radiator_watts

    async def _open_path(self, settings: dict) -> bool:
        """Hold the bypass and the support valves open, then check them and the number of open valves."""
        self.bypass_acknowledged = await self._set_bypass(settings, True)
        await self._open_support(settings)
        self._check_valves(settings)
        self.path_safe = self.bypass_acknowledged and self.valves_ok
        return self.path_safe

    def _support_state(self, entity_id: str, now: float) -> str:
        """Whether a support valve may help, or why not."""
        blocked = self._support_candidates.get(entity_id, "room_off")
        if blocked is not None:
            return blocked
        if now < self._support_paused.get(entity_id, 0.0):
            return "paused"
        status = self.valve_status.get(entity_id, "unavailable")
        if status in SMART_CONTROL_STATES or not self._can_open(entity_id):
            return status
        if entity_id in self._support_closing:
            return "closing"
        if entity_id in self._support:
            return "open" if status == "open" else "opening"
        return "ready"

    def _pause_support(self, valves: set[str], now: float) -> None:
        self._support_paused.update(dict.fromkeys(valves, now + SUPPORT_PAUSE_SECONDS))

    def _track_support(
        self, settings: dict, candidates: dict[str, str | None], starved: list[str], max_wait: float, now: float
    ) -> None:
        """Let go of support valves that may not help any more, and choose those the next start opens."""
        bypasses = bypass_entities(settings)
        others = self._asking_valves() | bypasses
        self._support_candidates = {eid: blocked for eid, blocked in candidates.items() if eid not in others}
        # Offered last cycle, but the room did not take them: they stay support valves
        self._support |= self._support_handed
        self._support_handed.clear()
        # Their own room asks, or they became a bypass: that control takes them over as they are.
        # A room can only drive a valve that answers, while there is heat; until then it stays here.
        if self.heat_available:
            self._support_handed = {eid for eid in self.support_valves & others if self._available(self.hass, eid)}
        for eid in self._support_handed | (self.support_valves & bypasses):
            self._support.discard(eid)
            self._support_closing.pop(eid, None)
            if eid in bypasses:
                self._released_bypasses.discard(eid)
                self._bypass_released = False

        if self.state == BoilerState.ON:
            self._pause_support(self._support - self.open_valves, now)
        elif self.state == BoilerState.PREOPENING:
            self._pause_support({eid for eid in self._support if not self._can_open(eid)}, now)
        self._support_over = False
        for eid in sorted(self._support):
            if self._support_state(eid, now) in SUPPORT_USABLE_STATES:
                continue
            rest = self.open_valves - set(self._support_closing) - {eid}
            if self.state == BoilerState.ON and not self._path_open(rest, bypasses):
                self._support_over = True
            else:
                self._support.discard(eid)
                self._support_closing[eid] = None

        running = self.state in (BoilerState.PREOPENING, BoilerState.ON)
        self._support_usable = {e for e in self._support if self._support_state(e, now) in SUPPORT_USABLE_STATES}
        self._support_planned = [] if running or self._manual_off else self._plan_support(settings, now)
        self._support_at = (
            min(self._demand_since.values()) + max_wait if self._support_planned and not starved else None
        )
        if not starved:
            self._support_planned = []
            if self.state != BoilerState.ON:
                self._support_usable = set()
        self._support_usable |= set(self._support_planned)

    def _plan_support(self, settings: dict, now: float) -> list[str]:
        """The support valves a start is short of, none when they would not be enough."""
        bypasses = bypass_entities(settings)
        if not self._demand_since or self._enough_valves_can_open(settings):
            return []
        if not any(self._available(self.hass, eid) for eid in bypasses):
            return []
        reach = {eid for eid in self._start_valves(settings) if self.valve_status.get(eid) != "unavailable"}
        missing = max(self.min_open_valves - len(reach), 0 if reach - bypasses else 1)
        ready = [
            eid
            for eid in self._support_candidates
            if eid not in reach and self._support_state(eid, now) in SUPPORT_USABLE_STATES
        ]
        return ready[:missing] if len(ready) >= missing else []

    def _begin_support(self) -> None:
        """The boiler is about to start: from now on the planned valves are held open."""
        for eid in self._support_planned:
            _LOGGER.info("Opening '%s' as a support valve: too few valves for the waiting rooms", eid)
            self._support.add(eid)
            self._support_closing.pop(eid, None)
            self._last_bypass_command.pop(eid, None)

    async def _open_support(self, settings: dict) -> None:
        """Open the support valves like the bypass, one try per minute. No child lock: only a loan."""
        for eid in sorted(self._support):
            if not self._available(self.hass, eid):
                continue
            target = float(settings.get("hydraulic_bypass_open_temperature", 28.0))
            limit = self.hass.states.get(eid).attributes.get("max_temp")
            if isinstance(limit, (int, float)):
                target = min(target, limit)
            if self._bypass_confirmed(eid, target):
                continue
            if monotonic() - self._last_bypass_command.get(eid, float("-inf")) < 60:
                continue
            self._last_bypass_command[eid] = monotonic()
            try:
                if (pair := self._valve_entities.get(eid)) is not None:
                    await async_release_valve(
                        self.hass, eid, pair.opening, pair.closing, area_id="boiler", idle_opening=pair.idle_opening
                    )
                context = make_roommind_context()
                for service, data in (
                    ("set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"}),
                    ("set_temperature", {"entity_id": eid, "temperature": target}),
                ):
                    await async_climate_call(self.hass, service, data, blocking=True, context=context)
            except Exception:
                _LOGGER.warning("Unable to open support valve '%s'", eid, exc_info=True)

    async def _close_support(self, now: float, post_delay: float) -> None:
        """Close the support valves that are done, never while the boiler needs them.

        A valve stays on record until it took an OFF and reports closed: one that drops out
        while open would otherwise stay open for good.
        """
        if not self._boiler_entity:
            safe = True
        elif self.state == BoilerState.ON:
            safe = self.valves_ok
        else:
            safe = (
                not self._shutdown_pending
                and not self._cooling_down(now, post_delay)
                and self._boiler_running() is False
            )
        if safe and self.state in (BoilerState.OFF, BoilerState.FAULT):
            self._support_closing.update(dict.fromkeys(self._support))
            self._support.clear()
        for eid, sent_at in list(self._support_closing.items()):
            if not self._available(self.hass, eid):
                continue
            attributes = self.hass.states.get(eid).attributes
            modes, minimum = attributes.get("hvac_modes") or [], attributes.get("min_temp")
            # Without an off mode the lowest setpoint closes the valve
            if modes and ("off" not in modes or set(modes) == {"off"}) and minimum is not None:
                closed = attributes.get("temperature") == minimum
                service, data = "set_temperature", {"entity_id": eid, "temperature": minimum}
            else:
                closed = self.hass.states.get(eid).state == "off"
                service, data = "set_hvac_mode", {"entity_id": eid, "hvac_mode": "off"}
            if closed and sent_at is not None:
                del self._support_closing[eid]
                continue
            if not safe or (sent_at is not None and now - sent_at < 60):
                continue
            try:
                if await async_climate_call(self.hass, service, data, blocking=True, context=make_roommind_context()):
                    self._support_closing[eid] = now
            except Exception:
                _LOGGER.warning("Unable to close support valve '%s'", eid, exc_info=True)

    def _cooling_down(self, now: float, post_delay: float) -> bool:
        return self._off_since is not None and now - self._off_since < post_delay

    async def _idle_bypass(self, settings: dict, now: float, post_delay: float) -> None:
        """Release the bypass, but not during post-circulation or unless the boiler reports off."""
        self.path_safe = False
        if self._cooling_down(now, post_delay):
            self.bypass_acknowledged = await self._set_bypass(settings, True)
        elif self._boiler_running() is False:
            await self._set_bypass(settings, False)
            self.bypass_acknowledged = False

    def _sibling_entities(self, entity_id: str, *, include_disabled: bool = False) -> list[Any]:
        """Registry entries of the same device, the disabled ones only on request."""
        try:
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            entry = registry.async_get(entity_id)
            if entry is None or not entry.device_id:
                return []
            return list(
                er.async_entries_for_device(registry, entry.device_id, include_disabled_entities=include_disabled)
            )
        except Exception:
            return []

    def _child_lock_switches(self, entity_id: str) -> list[str]:
        """Child-lock switches exposed by the bypass TRV's device, if any."""
        return [
            e.entity_id
            for e in self._sibling_entities(entity_id)
            if e.domain == "switch" and "child_lock" in (e.translation_key or e.entity_id)
        ]

    async def _lock_bypass(self, settings: dict, entity_id: str) -> None:
        """Keep physical buttons from taking the bypass out of forced heat.

        A press on the valve (or its vendor app) switches it to its own
        schedule mode, which drops the readback and trips the interlock.
        """
        if not settings.get("hydraulic_bypass_child_lock", True):
            return
        for lock_eid in self._child_lock_switches(entity_id):
            state = self.hass.states.get(lock_eid)
            if state is None or state.state != "off":
                continue
            if monotonic() - self._last_lock_command.get(lock_eid, float("-inf")) < 60:
                continue
            self._last_lock_command[lock_eid] = monotonic()
            try:
                await self.hass.services.async_call(
                    "switch",
                    "turn_on",
                    {"entity_id": lock_eid},
                    blocking=True,
                    context=make_roommind_context(),
                )
            except Exception:
                _LOGGER.warning("Unable to enable child lock '%s'", lock_eid, exc_info=True)

    async def _release_former_bypasses(self, settings: dict) -> None:
        """Unlock the buttons of valves that are no longer a bypass.

        The lock was RoomMind's (it re-enables it whenever it reads off), so a valve
        taken off the bypass list would otherwise stay locked for good.
        """
        current = {e for e in settings.get("hydraulic_bypass_entities", []) if e}
        if self._known_bypasses is not None:
            self._former_bypasses |= self._known_bypasses - current
        self._former_bypasses -= current
        self._known_bypasses = current
        if not settings.get("hydraulic_bypass_child_lock", True):
            return
        for entity_id in list(self._former_bypasses):
            released = True
            for lock_eid in self._child_lock_switches(entity_id):
                state = self.hass.states.get(lock_eid)
                if state is None or state.state != "on":
                    continue
                try:
                    await self.hass.services.async_call(
                        "switch",
                        "turn_off",
                        {"entity_id": lock_eid},
                        blocking=True,
                        context=make_roommind_context(),
                    )
                except Exception:
                    released = False
                    _LOGGER.warning("Unable to disable child lock '%s'", lock_eid, exc_info=True)
            if released:
                self._former_bypasses.discard(entity_id)

    async def _set_bypass(self, settings: dict, open_: bool) -> bool:
        bypasses = [e for e in settings.get("hydraulic_bypass_entities", []) if e]
        if not bypasses:
            return False
        if not open_:
            # Releasing control is intentionally conservative: RoomMind idles
            # the bypasses only after the boiler has been stopped and held.
            # A failed call or an unavailable bypass keeps the release pending
            # so the next tick retries it.
            released = True
            for entity_id in bypasses:
                if entity_id in self._released_bypasses:
                    continue
                if not self._available(self.hass, entity_id):
                    released = False
                    continue
                if self.hass.states.get(entity_id).state == "off":
                    self._released_bypasses.add(entity_id)
                    continue
                try:
                    await self.hass.services.async_call(
                        "climate",
                        "set_hvac_mode",
                        {"entity_id": entity_id, "hvac_mode": "off"},
                        blocking=True,
                        context=make_roommind_context(),
                    )
                    self._released_bypasses.add(entity_id)
                except Exception:
                    released = False
                    _LOGGER.warning("Unable to release boiler bypass '%s'", entity_id, exc_info=True)
            self._bypass_released = released
            return True
        self._bypass_released = False
        self._released_bypasses.clear()
        target = float(settings.get("hydraulic_bypass_open_temperature", 28.0))
        confirmed = False
        for entity_id in bypasses:
            if not self._available(self.hass, entity_id):
                continue
            await self._lock_bypass(settings, entity_id)
            if self._bypass_confirmed(entity_id, target):
                confirmed = True
                continue
            # Zigbee TRVs can take a full reporting cycle to acknowledge a
            # command. Retry, but do not flood the network every 30 seconds.
            if monotonic() - self._last_bypass_command.get(entity_id, float("-inf")) < 60:
                continue
            try:
                self._last_bypass_command[entity_id] = monotonic()
                await self.hass.services.async_call(
                    "climate",
                    "set_hvac_mode",
                    {"entity_id": entity_id, "hvac_mode": "heat"},
                    blocking=True,
                    context=make_roommind_context(),
                )
                await self.hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": entity_id, "temperature": target},
                    blocking=True,
                    context=make_roommind_context(),
                )
                confirmed = confirmed or self._bypass_confirmed(entity_id, target)
            except Exception:
                _LOGGER.warning("Unable to open boiler bypass '%s'", entity_id, exc_info=True)
        return confirmed

    async def _set_boiler(self, settings: dict, on: bool) -> bool:
        entity_id = settings.get("boiler_entity", "")
        if not self._available(self.hass, entity_id):
            return False
        control_type = settings.get("boiler_control_type", "climate")
        domain = "switch" if control_type == "switch" else "climate"
        service = (
            "turn_on" if on and domain == "switch" else "turn_off" if not on and domain == "switch" else "set_hvac_mode"
        )
        data = {"entity_id": entity_id}
        if service == "set_hvac_mode":
            data["hvac_mode"] = "heat" if on else "off"
        self._stop_confirmed = False
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True, context=make_roommind_context())
            self._off_pending = not on
            return True
        except Exception:
            _LOGGER.warning("Unable to change boiler '%s'", entity_id, exc_info=True)
            return False

    def _notify_unconfirmed(self, waiting: bool) -> None:
        """Say once that a removed boiler does not answer, and take it back when that ends."""
        if waiting == self._unconfirmed_notified:
            return
        self._unconfirmed_notified = waiting
        if waiting:
            _LOGGER.warning("Removed boiler '%s' does not answer: its valves stay open", self._boiler_entity)
        self._notify(
            f"La caldaia '{self._boiler_entity}' è stata tolta dalle impostazioni ma non risponde. Finché non "
            "risulta spenta, le sue valvole restano aperte e le nuove impostazioni della caldaia aspettano. "
            "Se il dispositivo non esiste più, controlla che la caldaia sia spenta e riavvia Home Assistant."
            if waiting
            else None,
            title="RoomMind: spegnimento non confermato",
            notification_id=UNCONFIRMED_NOTIFICATION_ID,
        )

    def _notify(
        self,
        message: str | None,
        title: str = "RoomMind: caldaia in blocco",
        notification_id: str = FAULT_NOTIFICATION_ID,
    ) -> None:
        """Raise (or clear) a persistent notification about the boiler, a fault by default."""
        try:
            from homeassistant.components import persistent_notification

            if message is None:
                persistent_notification.async_dismiss(self.hass, notification_id)
            else:
                persistent_notification.async_create(self.hass, message, title=title, notification_id=notification_id)
        except Exception:
            _LOGGER.debug("Boiler fault notification unavailable", exc_info=True)

    async def _enter_fault(self, settings: dict, reason: str, now: float) -> None:
        was_running = self.state == BoilerState.ON
        if not was_running:
            self._pause_support(self._support, now)
        self._shutdown_pending = not await self._set_boiler(settings, False)
        if self._shutdown_pending:
            _LOGGER.error("Boiler fault (%s) and the OFF command failed; retrying every cycle", reason)
        if was_running:
            self._off_since = now
        self.path_safe = False
        self.fault_reason = reason
        self.state, self._state_since = BoilerState.FAULT, now
        self._notify(
            f"{reason}. La caldaia è stata spenta per sicurezza; RoomMind riprova "
            "automaticamente finché le stanze chiedono calore."
        )

    def _off_long_enough(self, now: float, min_off: float) -> bool:
        if self._off_since is not None:
            return now - self._off_since >= min_off
        if min_off <= 0:
            return True
        # Stop time unknown (restart, reload): count from an uninterrupted "off"
        return self._off_seen_since is not None and now - self._off_seen_since >= min_off

    def _track_off(self, now: float) -> bool | None:
        """Read the boiler and keep the start of its current, uninterrupted off report."""
        running = self._boiler_running()
        if running is False:
            # last_changed tells a new off report from the same one: off, on and off again
            # between two cycles also restarts the count
            key = getattr(self.hass.states.get(self._boiler_entity), "last_changed", None)
            if self._off_seen_since is None or key != self._off_seen_key:
                self._off_seen_since, self._off_seen_key = now, key
            if self._stop_unseen and self.support_valves:
                self._off_since = now  # it may have stopped only now: post-circulation counts from here
            self._stop_confirmed, self._stop_unseen = True, False
        else:
            self._off_seen_since = None  # on, unknown or unavailable: off is not confirmed
            if running:
                self._stop_confirmed = self._stop_unseen = False
            elif not self._stop_confirmed:
                self._stop_unseen = True
        return running

    async def _async_sync_with_boiler(self, settings: dict, now: float) -> bool:
        """Follow what the boiler entity reports. True when this cycle is done."""
        running = self._track_off(now)
        if running is False:
            self._off_pending = False
        if self.state == BoilerState.ON:
            if running:
                self._seen_on = True
                self._dropped = False
            elif running is None:
                self._dropped = True
            elif self._dropped:
                # It lost power or the connection and came back off: nobody turned it off. Start
                # again the usual way, after the minimum off time.
                _LOGGER.warning("Boiler came back off after being unavailable; starting it again")
                self._off_since = now
                self.state, self._state_since = BoilerState.POSTSTOP, now
                await self._open_path(settings)
                return True
            else:
                since = self._on_since if self._on_since is not None else self._state_since
                if self._seen_on or now - since >= BOILER_REPORT_GRACE_SECONDS:
                    # Turned off outside RoomMind, or the start never got through. Either
                    # way RoomMind must not turn it back on for the same requests.
                    _LOGGER.warning("Boiler reports off while RoomMind had it on; waiting for new requests")
                    self._manual_off = True
                    self.blocked_reason = "manual_off" if self.demand_rooms else None
                    self._off_since = now
                    self.state, self._state_since = BoilerState.POSTSTOP, now
                    await self._open_path(settings)
                    return True
        elif running and self._off_pending:
            _LOGGER.error("Boiler still reports on after the OFF command; sending it again")
            await self._set_boiler(settings, False)
            self._off_since = now
            if self.state != BoilerState.FAULT:
                self.state = BoilerState.POSTSTOP
                self._state_since = now
            await self._open_path(settings)
            return True
        elif running and not self._shutdown_pending and settings.get("climate_control_active", True):
            # Turned on elsewhere, or still on after a restart: the ON checks below
            # stop it in this same cycle unless the valves are open.
            _LOGGER.info("Boiler reports on; taking it over")
            self._manual_off = False
            self.blocked_reason = None
            self._seen_on = True
            self._on_since = now
            self.fault_reason = None
            self._notify(None)
            self.state, self._state_since = BoilerState.ON, now
        return False

    async def async_reconcile(
        self,
        settings: dict,
        demand_rooms: set[str],
        valves_per_room: dict[str, int] | None = None,
        room_valves: dict[str, list[str]] | None = None,
        valve_entities: dict[str, ValveEntities] | None = None,
        radiator_watts: dict[str, float] | None = None,
        support: dict[str, str | None] | None = None,
    ) -> None:
        """Advance one safe transition. Missing safety configuration disables boiler.

        ``valves_per_room`` gives the radiator valves of each demanding room;
        with the default "valves" unit they are what the start quorum counts.
        ``room_valves`` lists the TRVs of every room, asking or not, and
        ``valve_entities`` the degrees of those RoomMind controls directly:
        they decide which valves are open. ``radiator_watts`` is the power of their radiators.
        ``support`` lists the valves allowed to open for other rooms, the preferred ones first,
        each with why its room cannot lend it now (None when it can).
        """
        finishing = self._finishing_run(settings)
        self._notify_unconfirmed(finishing and not self._available(self.hass, self._boiler_entity))
        if finishing:
            # Taken out of the settings while a support valve is open: stop it in the usual order first
            settings, demand_rooms, support = {**self._settings, "climate_control_active": False}, set(), None
        self._settings = settings
        if not settings.get("climate_control_active", True):
            demand_rooms = set()
        self.demand_rooms = set(demand_rooms)
        if settings.get("boiler_demand_unit", DEFAULT_BOILER_DEMAND_UNIT) == "rooms" or valves_per_room is None:
            self.demand_count = len(self.demand_rooms)
        else:
            self.demand_count = sum(max(1, int(valves_per_room.get(room, 1))) for room in self.demand_rooms)
        boiler_entity = settings.get("boiler_entity") or ""
        if boiler_entity != self._boiler_entity:
            # Another boiler, or none: the previous one's stop times say nothing about it
            self._off_since = self._off_seen_since = None
        self._boiler_entity = boiler_entity
        self._room_valves = room_valves or {}
        self._valve_entities = valve_entities or {}
        self._radiator_watts = radiator_watts or {}
        await self._release_former_bypasses(settings)
        if not self._boiler_entity:
            self.state = BoilerState.OFF
            self.path_safe = self.valves_ok = self.bypass_acknowledged = False
            self.valve_status = {}
            self.blocked_reason = self.wait_reason = self._support_at = None
            self._support_candidates = {}
            await self._close_support(monotonic(), 0.0)
            return
        self._check_valves(settings)
        now = monotonic()
        demand = bool(demand_rooms)
        self._demand_since = {room: self._demand_since.get(room, now) for room in demand_rooms}
        min_rooms = max(1, int(settings.get("boiler_min_demand_rooms", DEFAULT_BOILER_MIN_DEMAND_ROOMS)))
        max_wait = float(settings.get("boiler_max_wait_minutes", DEFAULT_BOILER_MAX_WAIT_MINUTES)) * 60
        starved = sorted(r for r, since in self._demand_since.items() if max_wait > 0 and now - since >= max_wait)
        if not demand:
            self._manual_off = self._idle_restarted = False
        self._track_support(settings, (support or {}) if max_wait > 0 else {}, starved, max_wait, now)
        # The long-wait waiver replaces the quorum and the radiator power, never the open valves
        enough_requests = self.demand_count >= min_rooms
        enough_power = self._check_radiator_power(settings)
        quorum = (enough_requests and enough_power) or bool(starved)
        self.blocked_reason = None
        if quorum and self._manual_off:
            self.blocked_reason = "manual_off"
        elif (quorum or enough_requests) and not self._enough_valves_can_open(settings):
            self.blocked_reason = "not_enough_valves"
        elif enough_requests and not quorum:
            self.blocked_reason = "not_enough_power"
        quorum = quorum and self.blocked_reason is None
        if (
            quorum
            and starved
            and not (enough_requests and enough_power)
            and self.state in (BoilerState.OFF, BoilerState.POSTSTOP)
        ):
            _LOGGER.info("Boiler quorum waived: %s waiting for heat too long", ", ".join(starved))
        pre_delay = float(settings.get("boiler_startup_delay_seconds", 30))
        post_delay = float(settings.get("boiler_shutdown_delay_seconds", 60))
        min_run = float(settings.get("boiler_min_run_minutes", DEFAULT_BOILER_MIN_RUN_MINUTES)) * 60
        min_off = float(settings.get("boiler_min_off_minutes", DEFAULT_BOILER_MIN_OFF_MINUTES)) * 60
        fault_retry = float(settings.get("boiler_fault_retry_minutes", DEFAULT_BOILER_FAULT_RETRY_MINUTES)) * 60

        try:
            await self._async_step(
                settings, now, demand, quorum, min_rooms, pre_delay, post_delay, min_run, min_off, fault_retry
            )
            await self._close_support(now, post_delay)
        finally:
            if self.state != BoilerState.ON:
                self._idle_since, self.stuck = None, False
            self._note_wait(now, quorum, enough_requests, starved, pre_delay, min_off, fault_retry)

    def _note_wait(
        self,
        now: float,
        quorum: bool,
        enough_requests: bool,
        starved: list[str],
        pre_delay: float,
        min_off: float,
        fault_retry: float,
    ) -> None:
        """Keep why the radiators wait and the deadlines of the state, for the diagnostics."""
        self._start_at = self._state_since + pre_delay
        self._fault_at = self._state_since + max(90.0, pre_delay * 2)
        self._retry_at = self._state_since + fault_retry
        if not self.demand_rooms or self.state == BoilerState.ON:
            self.wait_reason = None
        elif self.state == BoilerState.FAULT:
            self.wait_reason = "fault"
        elif self.blocked_reason:
            self.wait_reason = self.blocked_reason
        elif not quorum and not (enough_requests or starved):
            self.wait_reason = "quorum"
        elif self.state == BoilerState.PREOPENING:
            self.wait_reason = "starting"
        elif not self._off_long_enough(now, min_off):
            self.wait_reason = "min_off"
        elif self.state == BoilerState.POSTSTOP:
            self.wait_reason = "post_run"
        else:
            self.wait_reason = None

    async def _async_step(
        self,
        settings: dict,
        now: float,
        demand: bool,
        quorum: bool,
        min_rooms: int,
        pre_delay: float,
        post_delay: float,
        min_run: float,
        min_off: float,
        fault_retry: float,
    ) -> None:
        """One transition of the state machine."""
        if await self._async_sync_with_boiler(settings, now):
            return

        if self.state == BoilerState.OFF:
            if quorum and self._off_long_enough(now, min_off):
                if not settings.get("hydraulic_bypass_entities"):
                    await self._enter_fault(settings, "Nessuna valvola di bypass configurata", now)
                    return
                self._begin_support()
                await self._open_path(settings)
                # Allow state-report propagation during PREOPENING; never turn the
                # boiler on before HA confirms the bypass mode and setpoint.
                self.state, self._state_since = BoilerState.PREOPENING, now
                _LOGGER.info("Boiler demand %d/%d: opening hydraulic bypass", self.demand_count, min_rooms)
            elif not self._bypass_released:
                await self._idle_bypass(settings, now, post_delay)
        elif self.state == BoilerState.PREOPENING:
            # Lost the off confirmation meanwhile (unknown stop time): back to OFF, so the
            # AC fallback works while the minimum off time runs again
            if not quorum or not self._off_long_enough(now, min_off):
                # Demand fell below the start quorum before the burner fired.
                await self._idle_bypass(settings, now, post_delay)
                self.state, self._state_since = BoilerState.OFF, now
                return
            if not await self._open_path(settings):
                if now - self._state_since >= max(90.0, pre_delay * 2):
                    if self.bypass_acknowledged:
                        reason = f"Valvole aperte insufficienti: {len(self.open_valves)} su {self.min_open_valves}"
                    else:
                        reason = "Il bypass idraulico non ha confermato l'apertura"
                    _LOGGER.error("Refusing to start boiler: %s (%s)", reason, self.valve_status)
                    await self._enter_fault(settings, reason, now)
            elif now - self._state_since >= pre_delay:
                # Read again after the awaited valve work, right before firing, at the time it is now
                fired_at = monotonic()
                self._track_off(fired_at)
                if not self._off_long_enough(fired_at, min_off):
                    await self._idle_bypass(settings, now, post_delay)
                    self.state, self._state_since = BoilerState.OFF, now
                elif await self._set_boiler(settings, True):
                    self.state, self._state_since = BoilerState.ON, now
                    self._on_since = now
                    self._seen_on = self._dropped = False
                    self.fault_reason = None
                    self._notify(None)
                    _LOGGER.info("Boiler hydraulic path verified; starting boiler")
                else:
                    await self._enter_fault(settings, "Impossibile accendere la caldaia", now)
        elif self.state == BoilerState.ON:
            await self._open_path(settings)
            if not self.bypass_acknowledged:
                # Safety beats the minimum run time.
                _LOGGER.error("Hydraulic path lost while boiler active; shutting boiler down")
                await self._enter_fault(settings, "Il bypass idraulico ha perso la posizione aperta", now)
            elif not self.valves_ok or (
                (not demand or self._support_over) and (self._on_since is None or now - self._on_since >= min_run)
            ):
                if not self.valves_ok:
                    # So does the number of open valves, whatever the rooms still ask for.
                    _LOGGER.warning(
                        "Stopping boiler: %d open valves, %d needed including a bypass and another valve (%s)",
                        len(self.open_valves),
                        self.min_open_valves,
                        self.valve_status,
                    )
                # Keep the bypass open and retry next cycle if OFF did not go through.
                if await self._set_boiler(settings, False):
                    self._off_since = now
                    self.state, self._state_since = BoilerState.POSTSTOP, now
            elif not self._idle_too_long(now):
                self.stuck = False
            elif self._idle_restarted:
                # The restart did not help: stay on with the path open, it may still fire
                self.stuck = True
            elif (
                demand
                and (self._on_since is None or now - self._on_since >= min_run)
                and await self._set_boiler(settings, False)
            ):
                # One restart per demand, through the normal stop: post-circulation and minimum off time
                _LOGGER.warning("Boiler thermostat stays idle below its setpoint; restarting it once")
                self._idle_restarted = True
                self._off_since = now
                self.state, self._state_since = BoilerState.POSTSTOP, now
        elif self.state == BoilerState.POSTSTOP:
            if quorum and self._off_long_enough(now, min_off):
                self._begin_support()
                await self._open_path(settings)
                self.state, self._state_since = BoilerState.PREOPENING, now
            elif now - self._state_since >= post_delay:
                await self._idle_bypass(settings, now, post_delay)
                self.state, self._state_since = BoilerState.OFF, now
            else:
                await self._open_path(settings)
        elif self.state == BoilerState.FAULT:
            if self._shutdown_pending or self._cooling_down(now, post_delay):
                await self._set_bypass(settings, True)
            if self._shutdown_pending:
                # Safety first: nothing else happens until the boiler is off.
                self._shutdown_pending = not await self._set_boiler(settings, False)
                if self._shutdown_pending:
                    return
                self._off_since = now
            # Once OFF went through, do not re-send it every tick.
            if not demand:
                await self._idle_bypass(settings, now, post_delay)
                self.fault_reason = None
                self._notify(None)
                self.state, self._state_since = BoilerState.OFF, now
            elif now - self._state_since >= fault_retry:
                _LOGGER.warning("Boiler fault (%s): retrying", self.fault_reason)
                self.state, self._state_since = BoilerState.OFF, now
