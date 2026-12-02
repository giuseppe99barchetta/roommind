"""ACs that share an outdoor unit draw at most its power together, so they reserve at most that."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.managers.power_budget_manager import read_loads

from .conftest import _create_coordinator, _make_store_mock

LIVING, STUDY, OTHER = "climate.living_ac", "climate.study_ac", "climate.garage_ac"
SETTINGS = {"power_budget_enabled": True, "power_sensor": "sensor.house", "power_sensor_mode": "available"}


def _room(area, ac, sensor):
    return {
        "area_id": area,
        "devices": [{"entity_id": ac, "type": "ac", "role": "auto", "power_sensor_entity_id": sensor}],
        "heat_pump_power_watts": 0,
    }


ROOMS = {
    "living": _room("living", LIVING, "sensor.living_power"),
    "study": _room("study", STUDY, "sensor.study_power"),
    "garage": _room("garage", OTHER, "sensor.garage_power"),
}


def _group(cap):
    group = {"id": "g", "name": "Outdoor", "members": [LIVING, STUDY]}
    return {**group, "max_power_watts": cap} if cap is not None else group


def _home(hass, entry, cap=2000, watts=None, estimate=2184.0):
    states = {
        "sensor.house": SimpleNamespace(state="3000", attributes={"unit_of_measurement": "W"}),
        **{
            f"sensor.{area}_power": SimpleNamespace(state=str(value), attributes={"unit_of_measurement": "W"})
            for area, value in (watts or {}).items()
        },
    }
    store = _make_store_mock(ROOMS, {**SETTINGS, "compressor_groups": [_group(cap)]})
    store.get_room.side_effect = ROOMS.get
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(side_effect=states.get)
    coordinator = _create_coordinator(hass, entry)
    coordinator._compressor_manager.load_groups([_group(cap)])
    coordinator._energy_manager.budget_power_w = MagicMock(return_value=estimate)
    budget = coordinator._power_budget_manager
    budget.begin_cycle(hass, store.get_settings(), {})
    return coordinator, budget


@pytest.mark.parametrize("cap", [None, 0])
def test_without_a_limit_nothing_changes(hass, mock_config_entry, cap):
    coordinator, _ = _home(hass, mock_config_entry, cap)
    assert coordinator._ac_budget_w("study", "heating", 0) == 2184.0


def test_one_ac_reserves_at_most_the_group_limit(hass, mock_config_entry):
    coordinator, _ = _home(hass, mock_config_entry)
    assert coordinator._ac_budget_w("study", "heating", 0) == 2000.0
    assert coordinator._ac_budget_w("garage", "heating", 0) == 2184.0  # not in the group


def test_a_smaller_estimate_is_kept(hass, mock_config_entry):
    coordinator, _ = _home(hass, mock_config_entry, estimate=900.0)
    assert coordinator._ac_budget_w("study", "heating", 0) == 900.0


def test_a_running_member_leaves_only_the_rest(hass, mock_config_entry):
    coordinator, _ = _home(hass, mock_config_entry, watts={"living": 1100})
    assert coordinator._ac_budget_w("study", "heating", 0) == 900.0


def test_a_start_that_the_meter_does_not_show_yet_counts(hass, mock_config_entry):
    coordinator, budget = _home(hass, mock_config_entry, watts={"living": 0})
    assert budget.request_heat_pump("living", coordinator._ac_budget_w("living", "heating", 0), False)
    budget.start("living")
    assert coordinator._ac_budget_w("study", "heating", 0) == 1.0  # the group is at its limit


def test_the_larger_of_reservation_and_reading_counts(hass, mock_config_entry):
    coordinator, budget = _home(hass, mock_config_entry, watts={"living": 1500}, estimate=1200.0)
    assert budget.request_heat_pump("living", 1200.0, False)
    budget.start("living")
    assert coordinator._ac_budget_w("study", "heating", 0) == 500.0


def test_a_full_group_lets_another_member_join(hass, mock_config_entry):
    """The second unit adds about nothing once the outdoor unit runs at its limit."""
    coordinator, budget = _home(hass, mock_config_entry, watts={"living": 2100})
    watts = coordinator._ac_budget_w("study", "heating", 0)
    assert watts == 1.0
    assert budget.request_heat_pump("study", watts, False)


def test_running_loads_are_capped_as_well(hass, mock_config_entry):
    coordinator, _ = _home(hass, mock_config_entry, watts={"living": 900})
    sensors = hass.states.get.side_effect
    units = {LIVING: SimpleNamespace(state="heat", attributes={}), STUDY: SimpleNamespace(state="off", attributes={})}
    hass.states.get.side_effect = lambda eid: units.get(eid) or sensors(eid)
    loads = read_loads(hass, coordinator._energy_manager, ROOMS, cap=coordinator._group_power_cap)
    assert loads["running_loads"] == {"living": 2000.0}
