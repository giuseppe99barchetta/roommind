"""Central boiler control with a fail-closed hydraulic safety state machine."""

from __future__ import annotations

import logging
from enum import StrEnum
from time import monotonic
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import make_roommind_context
from ..control.direct_valve import BOILER_VALVE_OPEN_PERCENT, held_opening, read_percent
from ..utils.device_utils import ValveEntities

_LOGGER = logging.getLogger(__name__)

FAULT_NOTIFICATION_ID = "roommind_boiler_fault"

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

    @property
    def open_valves(self) -> set[str]:
        """Valves that count as open (each entity once, bypass or not)."""
        return {eid for eid, status in self.valve_status.items() if status == "open"}

    @property
    def reported_on(self) -> bool | None:
        """Whether the boiler entity reports on, None while it is unavailable."""
        return self._boiler_running()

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
        valves = bypasses.union(*self._room_valves.values())
        self.valve_status = {eid: self._valve_state(eid) for eid in sorted(valves)}
        opened = self.open_valves
        self.valves_ok = self.min_open_valves <= 1 or (
            len(opened) >= self.min_open_valves and bool(opened & bypasses) and bool(opened - bypasses)
        )

    def _start_valves(self, settings: dict) -> set[str]:
        """Valves that a start could use: those open now, bypasses and those of asking rooms."""
        bypasses = bypass_entities(settings)
        asking = {eid for room in self.demand_rooms for eid in self._room_valves.get(room, [])}
        # RoomMind moves the degrees of a valve it controls directly; any other limit stays as it is
        usable = {
            eid
            for eid in asking
            if self.valve_status.get(eid) != "unavailable"
            and (
                eid in self._valve_entities
                or self.valve_status.get(eid) not in ("opening_limited", "position_unknown", "no_feedback")
            )
        }
        # RoomMind cannot turn smart control off, so such a valve never counts, bypass or not
        smart = {eid for eid, status in self.valve_status.items() if status in SMART_CONTROL_STATES}
        return (self.open_valves | bypasses | usable) - smart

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
        """Hold the bypass open, then check it and the number of open valves."""
        self.bypass_acknowledged = await self._set_bypass(settings, True)
        self._check_valves(settings)
        self.path_safe = self.bypass_acknowledged and self.valves_ok
        return self.path_safe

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
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True, context=make_roommind_context())
            self._off_pending = not on
            return True
        except Exception:
            _LOGGER.warning("Unable to change boiler '%s'", entity_id, exc_info=True)
            return False

    def _notify(self, message: str | None) -> None:
        """Raise (or clear) a persistent notification for boiler faults."""
        try:
            from homeassistant.components import persistent_notification

            if message is None:
                persistent_notification.async_dismiss(self.hass, FAULT_NOTIFICATION_ID)
            else:
                persistent_notification.async_create(
                    self.hass, message, title="RoomMind: caldaia in blocco", notification_id=FAULT_NOTIFICATION_ID
                )
        except Exception:
            _LOGGER.debug("Boiler fault notification unavailable", exc_info=True)

    async def _enter_fault(self, settings: dict, reason: str, now: float) -> None:
        was_running = self.state == BoilerState.ON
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
        else:
            self._off_seen_since = None  # on, unknown or unavailable: off is not confirmed
        return running

    async def _async_sync_with_boiler(self, settings: dict, now: float) -> bool:
        """Follow what the boiler entity reports. True when this cycle is done."""
        running = self._track_off(now)
        if running is False:
            self._off_pending = False
        if self.state == BoilerState.ON:
            if running:
                self._seen_on = True
            elif running is False:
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
    ) -> None:
        """Advance one safe transition. Missing safety configuration disables boiler.

        ``valves_per_room`` gives the radiator valves of each demanding room;
        with the default "valves" unit they are what the start quorum counts.
        ``room_valves`` lists the TRVs of every room, asking or not, and
        ``valve_entities`` the degrees of those RoomMind controls directly:
        they decide which valves are open. ``radiator_watts`` is the power of their radiators.
        """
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
            self.blocked_reason = self.wait_reason = None
            return
        self._check_valves(settings)
        now = monotonic()
        demand = bool(demand_rooms)
        self._demand_since = {room: self._demand_since.get(room, now) for room in demand_rooms}
        min_rooms = max(1, int(settings.get("boiler_min_demand_rooms", DEFAULT_BOILER_MIN_DEMAND_ROOMS)))
        max_wait = float(settings.get("boiler_max_wait_minutes", DEFAULT_BOILER_MAX_WAIT_MINUTES)) * 60
        starved = sorted(r for r, since in self._demand_since.items() if max_wait > 0 and now - since >= max_wait)
        if not demand:
            self._manual_off = False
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
        finally:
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
                    self._seen_on = False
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
            elif not self.valves_ok or (not demand and (self._on_since is None or now - self._on_since >= min_run)):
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
        elif self.state == BoilerState.POSTSTOP:
            if quorum and self._off_long_enough(now, min_off):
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
