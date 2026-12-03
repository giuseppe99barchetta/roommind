"""A room's lasting heat source strategy, apart from a person's (timed) heat source choice.

The strategy is part of the automatic routing: a manual choice other than "auto", a device
hold and every protection come first. It only acts on the standard routing (radiators =
"primary", AC = "secondary") of a room with both kinds of device, while heating.

Stored on the room as ``heat_source_strategy`` plus one ``heat_source_fallback_<name>``
switch per fallback. The "only" strategies are "prefer" with every fallback off.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..utils.device_utils import get_ac_eids, get_trv_eids

KEY = "heat_source_strategy"
STRATEGIES = ("auto", "prefer_ac", "prefer_radiators", "ac_only", "radiators_only")
FALLBACKS = ("unavailable", "outdoor", "power", "deficit", "response")
FALLBACK_DEFAULTS = {"unavailable": True, "outdoor": True, "power": False, "deficit": False, "response": False}
UNAVAILABLE_GRACE_SECONDS = 600  # an AC that drops off the network for a moment is no reason for the boiler
TARGET_REACHED = "delta_t <= 0"  # the standard routing's reason when the room needs no heat

_PREFERRED = {
    "prefer_ac": "ac",
    "ac_only": "ac",
    "prefer_radiators": "thermostat",
    "radiators_only": "thermostat",
}


def fallback_key(name: str) -> str:
    """The room key of one fallback switch."""
    return f"heat_source_fallback_{name}"


@dataclass(frozen=True)
class StrategyPolicy:
    """What a room's strategy allows this cycle."""

    strategy: str = "auto"
    preferred: str | None = None  # "ac" | "thermostat" | None (automatic)
    fallbacks: frozenset[str] = frozenset()

    @property
    def active(self) -> bool:
        return self.preferred is not None

    def allows(self, name: str) -> bool:
        """Whether the other source may heat for this reason (always true without a strategy)."""
        return not self.active or name in self.fallbacks


AUTO = StrategyPolicy()


def configured(room: dict) -> str:
    """The room's stored strategy, "auto" when missing or unknown."""
    value = room.get(KEY)
    return value if value in STRATEGIES else "auto"


def applies(room: dict) -> bool:
    """Whether a strategy can act on this room: standard routing over radiators and an AC."""
    devices = room.get("devices", [])
    return bool(
        room.get("temperature_sensor")  # without it the routing never runs
        and room.get("heat_source_orchestration", False)
        and not room.get("native_heat_source", False)
        and get_trv_eids(devices)
        and get_ac_eids(devices)
    )


def policy(room: dict) -> StrategyPolicy:
    """The room's strategy as a policy; automatic where it cannot act."""
    strategy = configured(room)
    if strategy == "auto" or not applies(room):
        return AUTO
    allowed: frozenset[str] = frozenset()
    if strategy.startswith("prefer_"):
        allowed = frozenset(name for name in FALLBACKS if bool(room.get(fallback_key(name), FALLBACK_DEFAULTS[name])))
        if strategy == "prefer_radiators":
            allowed -= {"outdoor", "power"}  # radiators have no outdoor limit and use no electric budget
    return StrategyPolicy(strategy, _PREFERRED[strategy], allowed)


def route(
    plan: Any,
    pol: StrategyPolicy,
    *,
    power_fraction: float,
    ac_allowed: bool,
    unusable: set[str],
    grace_over: bool,
    hold_radiators: bool = False,
    insufficient: bool = False,
) -> str | None:
    """Route a standard heat source plan by the strategy. Returns the reason, None when untouched.

    *ac_allowed*: the outdoor temperature is not below the AC's heating limit.
    *unusable*: devices in the plan that cannot heat now (suspended, or listed only to be parked).
    *grace_over*: the preferred source has been unusable long enough for the unavailable fallback.
    *hold_radiators*: once the AC is usable again, keep the radiators of a fallback that the boiler
    still needs (its minimum run).
    *insufficient*: the room's learned response says the preferred source cannot reach the
    target on its own (P1); with the "response" fallback the other source helps.
    """
    # "none" is a reached target, unless the routing found no device at all (then the strategy explains)
    if not pol.active or plan.active_sources == "inactive":
        return None
    if plan.active_sources == "none" and plan.reason == TARGET_REACHED:
        return None
    preferred = pol.preferred
    other = "thermostat" if preferred == "ac" else "ac"

    def usable(command: Any) -> bool:
        return command.entity_id not in unusable and (command.device_type != "ac" or ac_allowed)

    usable_preferred = {c.entity_id for c in plan.commands if c.device_type == preferred and usable(c)}
    usable_other = {c.entity_id for c in plan.commands if c.device_type == other and usable(c)}

    def heat_with(entity_ids: set[str], reason: str, keep_fractions: bool = False) -> str:
        for command in plan.commands:
            was_active, command.active = command.active, command.entity_id in entity_ids
            if not (keep_fractions and was_active):  # the evaluator's own split of "both" stays
                command.power_fraction = power_fraction if command.active else 0.0
            command.reason = reason
        types = {c.device_type for c in plan.commands if c.active}
        plan.active_sources = (
            ("both" if types == {"ac", "thermostat"} else "secondary" if types == {"ac"} else "primary")
            if types
            else "none"
        )
        plan.reason = reason
        return reason

    if usable_preferred:
        # Before the boiler hold: a weak AC keeps heating beside the radiators it called in
        if insufficient and pol.allows("response") and usable_other:
            return heat_with(usable_preferred | usable_other, "fallback_insufficient_response")
        if hold_radiators and preferred == "ac" and usable_other:
            # The AC is back, but the boiler run the fallback started is still young
            return heat_with(usable_other, "fallback_hold_boiler_min_run")
        if plan.active_sources == "both" and pol.allows("deficit") and usable_other:
            return heat_with(usable_preferred | usable_other, "fallback_deficit", keep_fractions=True)
        return heat_with(usable_preferred, "preferred_heat_pump" if preferred == "ac" else "preferred_radiators")
    if preferred == "ac" and not ac_allowed:
        # Too cold for the AC: only the outdoor fallback decides, it is no outage
        if not pol.allows("outdoor"):
            return heat_with(set(), "fallback_disabled_by_policy")
        if usable_other:
            return heat_with(usable_other, "fallback_outdoor_limit")
        return heat_with(set(), "no_usable_source")
    if not pol.allows("unavailable"):
        return heat_with(set(), "fallback_disabled_by_policy")
    if not grace_over:
        return heat_with(set(), "waiting_preferred_source")
    if usable_other:
        return heat_with(usable_other, "fallback_device_unavailable")
    return heat_with(set(), "no_usable_source")  # the fallback is allowed, but it cannot run either
