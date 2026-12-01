"""Estimate what a kWh of heat costs from the boiler and from the ACs.

This is shown only and never chooses a source. Nothing is assumed for a missing price,
efficiency or COP. The electricity used by the boiler and its pump is not counted.
"""

from __future__ import annotations

from typing import Any

from ..const import DEFAULT_GAS_KWH_PER_M3

# Outdoor temperatures of the two COP settings (°C)
COP_COLD_OUTDOOR = -7.0
COP_WARM_OUTDOOR = 7.0
# A smaller difference says nothing: the COP is only an estimate
SIMILAR = 0.05

_REQUIRED = (
    "energy_price_per_kwh",
    "gas_price_per_m3",
    "boiler_efficiency_percent",
    "heat_pump_cop_warm",
    "heat_pump_cop_cold",
)


def compare_costs(settings: dict, outdoor: float | None) -> dict[str, Any]:
    """Costs per kWh of heat; a value is None when something it needs is missing."""
    values = {key: max(0.0, float(settings.get(key) or 0)) for key in _REQUIRED}
    electricity, gas, efficiency, warm, cold = values.values()
    gas_kwh = float(settings.get("gas_kwh_per_m3") or DEFAULT_GAS_KWH_PER_M3)

    boiler = gas / (gas_kwh * efficiency / 100) if gas and efficiency else None
    needed = electricity / boiler if electricity and boiler else None

    slope = (warm - cold) / (COP_WARM_OUTDOOR - COP_COLD_OUTDOOR) if warm and cold else None
    cop = None
    if slope is not None and outdoor is not None and outdoor >= COP_COLD_OUTDOOR:
        # Not extended: colder is unknown, and warmer counts as no better than the warm value
        cop = cold + slope * (min(outdoor, COP_WARM_OUTDOOR) - COP_COLD_OUTDOOR)
    ac = electricity / cop if electricity and cop else None

    equal_at = None
    if needed is not None and slope is not None and slope > 0 and cold <= needed <= warm:
        equal_at = COP_COLD_OUTDOOR + (needed - cold) / slope

    cheaper = None
    if ac is not None and boiler is not None:
        if abs(ac - boiler) <= SIMILAR * max(ac, boiler):
            cheaper = "similar"
        else:
            cheaper = "ac" if ac < boiler else "boiler"

    def rounded(value: float | None, digits: int) -> float | None:
        return None if value is None else round(value, digits)

    return {
        "boiler_cost": rounded(boiler, 4),
        "ac_cost": rounded(ac, 4),
        "cop": rounded(cop, 2),
        "break_even_cop": rounded(needed, 2),
        "break_even_outdoor": rounded(equal_at, 1),
        "outdoor": rounded(outdoor, 1),
        "cheaper": cheaper,
        "missing": [key for key, value in values.items() if not value],
    }
