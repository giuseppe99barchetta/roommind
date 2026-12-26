"""Read-only preview of AC electrical admission and existing room decisions."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from homeassistant.core import HomeAssistant

from ..managers.power_budget_manager import read_loads
from ..utils.device_utils import get_ac_eids, is_compressor_active
from ..utils.room_insights import build_decision_reasons


def build_control_preview(
    hass: HomeAssistant, settings: dict, rooms: dict, coordinator: Any, mode: str = "cooling"
) -> dict:
    """Simulate one hypothetical AC request per room; do not actuate devices.

    This is a power/compressor safety preview, not a new MPC forecast. The
    existing coordinator live state supplies the current decision reasons.
    """
    if mode not in ("heating", "cooling", "dry"):
        raise ValueError("Unsupported preview mode")
    energy = coordinator._energy_manager
    loads = read_loads(hass, energy, rooms)
    running_rooms = set(loads["running_loads"])

    # Copies, so open starts and group slots count but the live ones never change.
    budget = deepcopy(coordinator._power_budget_manager)
    compressor = deepcopy(coordinator._compressor_manager)
    budget.begin_cycle(hass, settings, **loads, one_at_a_time=coordinator.starts_one_at_a_time())
    simulated_rooms = {}
    preview_order = sorted(
        rooms,
        key=lambda area_id: (coordinator.rooms.get(area_id, {}).get("coordination_rank", 9999), area_id),
    )
    for area_id in preview_order:
        room = rooms[area_id]
        acs = get_ac_eids(room.get("devices", []))
        if not acs:
            continue
        nominal_w = float(room.get("heat_pump_power_watts", 0) or 0)
        _, source, samples = energy.budget_power_estimate(area_id, mode, nominal_w)
        # What a start of this room really reserves now: solo, or joining a settled run
        watts = coordinator._ac_start_budget_w(area_id, mode, nominal_w)
        live = coordinator.rooms.get(area_id, {})
        physical_running = area_id in running_rooms
        # Head by head, as they are sent: each one that fits takes its slot before the next is checked
        owner = f"preview:{area_id}"
        blocks: set[str] = set()
        fitting = 0
        for eid in acs:
            if is_compressor_active(hass.states.get(eid)):
                continue
            block = None if compressor.check_can_activate(eid) else compressor.activation_block_reason(eid)
            if block is None:
                compressor.claim(eid, owner)
                fitting += 1
            else:
                blocks.add(block)
        enabled = bool(settings.get("climate_control_active", True)) and room.get("climate_control_enabled", True)
        if room.get("is_outdoor") or not enabled:
            reason = "control_disabled"
        elif live.get("window_open") or live.get("window_pending") or live.get("force_off"):
            reason = "room_safety"
        elif not physical_running and not fitting:
            reason = "max_active" if blocks == {"max_active"} else "compressor_protection"
        elif not budget.request_heat_pump(area_id, watts, physical_running):
            reason = "start_in_progress" if budget.denial(area_id) == "start_in_progress" else "power_budget"
        else:
            reason = "eligible"  # Its heads keep their slots: the next room sees them taken
        if reason != "eligible":
            compressor.drop_planned(owner)
        simulated_rooms[area_id] = {
            "watts": watts,
            "source": source,
            "samples": samples,
            "already_running": physical_running,
            "would_allow": reason == "eligible",
            "reason": reason,
            "current_decision_reasons": build_decision_reasons(live),
        }
    status = budget.status()
    boiler = coordinator._boiler_manager
    diagnostics = boiler.diagnostics()
    return {
        "mode": mode,
        "read_only": True,
        "scope": "electrical_and_compressor_admission_only",
        "climate_control_active": bool(settings.get("climate_control_active", True)),
        "house_available_watts": status.available_watts,
        "power_sensor_healthy": status.sensor_healthy,
        "power_sensor_age_seconds": status.sensor_age_seconds,
        "boiler_state": boiler.state.value,
        "boiler": {
            key: diagnostics[key]
            for key in (
                "wait_reason",
                "fault_reason",
                "start_in_seconds",
                "retry_in_seconds",
                "pending_valves",
                "support_open",
                "support_candidates",
                "support_in_seconds",
            )
        },
        "boiler_demand_rooms": sorted(boiler.demand_rooms),
        "bypass_acknowledged": boiler.bypass_acknowledged,
        "rooms": simulated_rooms,
    }
