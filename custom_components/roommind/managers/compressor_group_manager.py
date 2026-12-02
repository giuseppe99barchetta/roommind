"""Compressor group manager for short-cycle protection.

Prevents outdoor compressor units from short-cycling by enforcing
minimum run and off times across all indoor units sharing a compressor.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from time import monotonic

from ..const import (
    BANGBANG_HEAT_HYSTERESIS,
    DEFAULT_COMPRESSOR_MIN_OFF_MINUTES,
    DEFAULT_COMPRESSOR_MIN_RUN_MINUTES,
    DEFAULT_CONFLICT_RESOLUTION,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class CompressorGroupConfig:
    """Persisted configuration for a compressor group."""

    id: str
    name: str
    members: list[str]
    min_run_seconds: float
    min_off_seconds: float
    master_entity: str = ""
    conflict_resolution: str = "heating_priority"
    action_script: str = ""
    enforce_uniform_mode: bool = False
    # Gap (K) that starts heating while the whole group is off; the normal gap joins a running group
    start_margin: float = BANGBANG_HEAT_HYSTERESIS
    # How long the last AC may run on gently once its room is warm enough (0 = off)
    modulate_seconds: float = 0.0
    # Most the outdoor unit draws with all its members on (W, 0 = unknown)
    max_power_w: float = 0.0


@dataclass
class CompressorGroupState:
    """In-memory runtime state for a compressor group."""

    active_members: set[str] = field(default_factory=set)
    compressor_on_since: float | None = None
    compressor_off_since: float | None = None
    master_action: str | None = None
    # Group demand; differs from master_action only when the master cannot apply it.
    demand_action: str | None = None
    master_on_since: float | None = None
    master_off_since: float | None = None
    member_started_at: dict[str, float] = field(default_factory=dict)
    modulating_since: dict[str, float] = field(default_factory=dict)


class CompressorGroupManager:
    """Manage compressor groups and enforce min-run/min-off constraints."""

    def __init__(self) -> None:
        self._groups: dict[str, CompressorGroupConfig] = {}
        self._states: dict[str, CompressorGroupState] = {}
        self._entity_to_group: dict[str, str] = {}

    def load_groups(self, groups: list[dict]) -> None:
        """Load groups from settings. Preserve state for unchanged groups."""
        new_groups: dict[str, CompressorGroupConfig] = {}
        new_entity_map: dict[str, str] = {}
        for g in groups:
            gid = g["id"]
            new_groups[gid] = CompressorGroupConfig(
                id=gid,
                name=g.get("name", ""),
                members=g.get("members", []),
                min_run_seconds=g.get("min_run_minutes", DEFAULT_COMPRESSOR_MIN_RUN_MINUTES) * 60,
                min_off_seconds=g.get("min_off_minutes", DEFAULT_COMPRESSOR_MIN_OFF_MINUTES) * 60,
                master_entity=g.get("master_entity", ""),
                conflict_resolution=g.get("conflict_resolution", DEFAULT_CONFLICT_RESOLUTION),
                action_script=g.get("action_script", ""),
                enforce_uniform_mode=g.get("enforce_uniform_mode", False),
                start_margin=float(g.get("start_margin", BANGBANG_HEAT_HYSTERESIS)),
                modulate_seconds=float(g.get("modulate_minutes", 0)) * 60,
                max_power_w=float(g.get("max_power_watts", 0) or 0),
            )
            for eid in g.get("members", []):
                new_entity_map[eid] = gid
            if gid not in self._states:
                self._states[gid] = CompressorGroupState()
            else:
                state = self._states[gid]
                state.active_members &= set(g.get("members", []))
                for times in (state.member_started_at, state.modulating_since):
                    for stale in set(times) - state.active_members:
                        del times[stale]
        # Remove state for deleted groups
        for old_id in list(self._states):
            if old_id not in new_groups:
                del self._states[old_id]
        self._groups = new_groups
        self._entity_to_group = new_entity_map

    def check_can_activate(self, entity_id: str) -> bool:
        """Can this entity be turned on?

        Returns False if the entity's compressor group is in min-off phase
        (compressor recently turned off and hasn't waited long enough).
        Returns True if entity is not in any group.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return True
        state = self._states[group_id]
        if state.active_members:
            return True  # Compressor already running, can join
        if state.compressor_off_since is None:
            return True  # No known off time (e.g. after restart)
        elapsed = monotonic() - state.compressor_off_since
        return elapsed >= self._groups[group_id].min_off_seconds

    def start_margin(self, entity_id: str) -> float | None:
        """Gap needed to start the entity's group, None when the normal start difference applies."""
        group = self._groups.get(self._entity_to_group.get(entity_id, ""))
        if group is None or group.start_margin <= BANGBANG_HEAT_HYSTERESIS:
            return None
        return group.start_margin

    def power_limit(self, entity_id: str) -> tuple[float, list[str]] | None:
        """The power limit of the entity's group and its members, None without one."""
        group = self._groups.get(self._entity_to_group.get(entity_id, ""))
        if group is None or group.max_power_w <= 0:
            return None
        return group.max_power_w, group.members

    def group_members(self, entity_id: str) -> tuple[list[str], set[str]]:
        """All members of the entity's group, and those tracked as active."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return [], set()
        return self._groups[group_id].members, self._states[group_id].active_members

    def check_must_stay_active(self, entity_id: str) -> bool:
        """Must this entity stay active?

        Returns True if this is the last active member in its group
        AND the compressor hasn't run long enough (min-run not reached).
        Returns False if entity is not in any group.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return False
        state = self._states[group_id]
        if entity_id not in state.active_members:
            return False  # Not active, doesn't need to stay active
        if len(state.active_members) > 1:
            return False  # Other members still active, this one can turn off
        if state.compressor_on_since is None:
            return False  # No known on time (e.g. after restart)
        elapsed = monotonic() - state.compressor_on_since
        return elapsed < self._groups[group_id].min_run_seconds

    def modulation_seconds(self, entity_id: str) -> float:
        """How long the entity may run on near its target, 0 unless it alone keeps the compressor on."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return 0.0
        group = self._groups[group_id]
        # These follow the rooms' modes, and the room is already idle
        if group.master_entity or group.action_script or group.enforce_uniform_mode:
            return 0.0
        return group.modulate_seconds if self._states[group_id].active_members == {entity_id} else 0.0

    def keep_modulating(self, entity_id: str) -> bool:
        """Let the entity run on, counted from the first call since it last heated."""
        seconds = self.modulation_seconds(entity_id)
        if not seconds:
            return False
        now = monotonic()
        since = self._states[self._entity_to_group[entity_id]].modulating_since.setdefault(entity_id, now)
        return now - since < seconds

    def end_modulation(self, entity_id: str) -> None:
        """The entity heats again: its next modulation gets its full time."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is not None:
            self._states[group_id].modulating_since.pop(entity_id, None)

    def update_member(self, entity_id: str, is_active: bool) -> None:
        """Update tracking after commands are sent."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return
        state = self._states[group_id]
        was_running = len(state.active_members) > 0
        if is_active:
            if entity_id not in state.active_members:
                state.member_started_at[entity_id] = monotonic()
            state.active_members.add(entity_id)
        else:
            state.active_members.discard(entity_id)
            state.member_started_at.pop(entity_id, None)
            state.modulating_since.pop(entity_id, None)
        is_running = len(state.active_members) > 0
        # Track transitions
        if not was_running and is_running:
            state.compressor_on_since = monotonic()
            state.compressor_off_since = None
        elif was_running and not is_running:
            state.compressor_off_since = monotonic()
            state.compressor_on_since = None

    def assume_just_stopped(self, entity_id: str) -> None:
        """Start the minimum off time when the real stop is unknown (after a restart)."""
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return
        state = self._states[group_id]
        if not state.active_members and state.compressor_off_since is None:
            state.compressor_off_since = monotonic()

    def recently_started(self, entity_id: str, within_seconds: float) -> bool:
        """True if this member was marked active less than *within_seconds* ago.

        Devices report their new state with a delay (polling integrations), so
        an "off" reading right after a start is not a manual switch-off.
        """
        group_id = self._entity_to_group.get(entity_id)
        if group_id is None:
            return False
        started = self._states[group_id].member_started_at.get(entity_id)
        return started is not None and monotonic() - started < within_seconds

    def get_group_for_entity(self, entity_id: str) -> str | None:
        """Return group ID for an entity, or None."""
        return self._entity_to_group.get(entity_id)

    def get_groups(self) -> dict[str, CompressorGroupConfig]:
        """Return all group configs."""
        return self._groups

    def get_state(self, group_id: str) -> CompressorGroupState | None:
        """Return runtime state for a group."""
        return self._states.get(group_id)

    def get_enforced_action(self, entity_id: str) -> str | None:
        """Return the group's resolved action if uniform mode is enforced, else None."""
        gid = self._entity_to_group.get(entity_id)
        if gid is None:
            return None
        group = self._groups.get(gid)
        if group is None or not group.enforce_uniform_mode:
            return None
        state = self._states.get(gid)
        return state.demand_action if state else None

    def check_master_can_switch(self, group_id: str, new_action: str) -> bool:
        """Check if the master device is allowed to switch to *new_action*.

        Enforces min-run (must stay active long enough) and min-off (must stay
        off long enough) timing constraints, mirroring the member-level guards.
        """
        state = self._states.get(group_id)
        if state is None:
            return True
        group = self._groups.get(group_id)
        if group is None:
            return True
        prev = state.master_action
        if prev == new_action:
            return True  # no transition

        # Min-run: master is active and hasn't run long enough
        if prev is not None and prev != "idle" and new_action == "idle":
            if state.master_on_since is not None:
                elapsed = monotonic() - state.master_on_since
                if elapsed < group.min_run_seconds:
                    return False

        # Min-off: master is idle and hasn't been off long enough
        if (prev is None or prev == "idle") and new_action != "idle":
            if state.master_off_since is not None:
                elapsed = monotonic() - state.master_off_since
                if elapsed < group.min_off_seconds:
                    return False

        return True

    def set_demand_action(self, group_id: str, action: str) -> None:
        """Record the group demand without a physical master transition."""
        state = self._states.get(group_id)
        if state is not None:
            state.demand_action = action

    def set_master_action(self, group_id: str, action: str) -> None:
        """Record the master entity's resolved action after commands are sent."""
        state = self._states.get(group_id)
        if state is None:
            return
        prev = state.master_action
        state.master_action = action
        state.demand_action = action
        if action != "idle" and (prev is None or prev == "idle"):
            state.master_on_since = monotonic()
            state.master_off_since = None
        elif action == "idle" and prev is not None and prev != "idle":
            state.master_on_since = None
            state.master_off_since = monotonic()


def resolve_master_action(
    room_modes: list[str],
    conflict_resolution: str,
    outdoor_temp: float | None,
    outdoor_heating_max: float,
) -> str:
    """Determine master entity action from aggregate room modes.

    Returns "heat", "cool", or "idle".
    """
    n_heating = sum(1 for m in room_modes if m == "heating")
    n_cooling = sum(1 for m in room_modes if m == "cooling")

    if n_heating == 0 and n_cooling == 0:
        return "idle"
    if n_heating > 0 and n_cooling == 0:
        return "heat"
    if n_cooling > 0 and n_heating == 0:
        return "cool"

    # Conflict: both heating and cooling rooms exist
    if conflict_resolution == "cooling_priority":
        return "cool"
    if conflict_resolution == "majority":
        if n_cooling > n_heating:
            return "cool"
        return "heat"  # heating wins on tie (frost-safe)
    if conflict_resolution == "outdoor_temp":
        if outdoor_temp is None:
            return "heat"  # no sensor → frost-safe fallback
        return "heat" if outdoor_temp <= outdoor_heating_max else "cool"
    # Default: heating_priority
    return "heat"
