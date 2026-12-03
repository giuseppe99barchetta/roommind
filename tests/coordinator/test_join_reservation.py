"""A head joining a settled run of its outdoor unit reserves the join, not a cold start."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.roommind.const import SETTLED_RUN_SECONDS

from .test_group_power_cap import LIVING, OTHER, STUDY, _home

POWER = {"living": "sensor.living_power"}


def _settle(coordinator, eid, seconds=SETTLED_RUN_SECONDS, state="heat"):
    coordinator._ac_running_since[eid] = time.monotonic() - seconds
    shown = SimpleNamespace(state=state, attributes={"hvac_action": "heating" if state != "off" else "off"})
    get = coordinator.hass.states.get.side_effect
    coordinator.hass.states.get.side_effect = lambda e: shown if e == eid else get(e)


@pytest.fixture
def home(hass, mock_config_entry):
    coordinator, budget = _home(hass, mock_config_entry, cap=0, estimate=2100.0)
    return coordinator


def test_a_settled_peer_makes_it_a_join(home):
    _settle(home, LIVING)
    assert home._ac_start_budget_w("study", "heating", 0) == pytest.approx(0.6 * 2100.0)


def test_a_peer_that_stopped_since_its_observation_is_no_join(home):
    """Seen settled at the start of the cycle, off by the time a later room asks."""
    _settle(home, LIVING, state="off")
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


def test_a_peer_being_stopped_is_no_join(home):
    _settle(home, LIVING)
    home._compressor_manager.update_member(LIVING, True)
    home._compressor_manager.stop_member(LIVING, confirmed=False)
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


@pytest.mark.parametrize("seconds", [0, SETTLED_RUN_SECONDS - 5])
def test_a_peer_running_for_less_than_five_minutes_is_no_join(home, seconds):
    _settle(home, LIVING, seconds)
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


def test_no_peer_or_a_peer_outside_the_group_is_no_join(home):
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0
    _settle(home, OTHER)  # The garage AC has its own outdoor unit
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


def test_the_candidate_never_counts_itself(home):
    _settle(home, STUDY)
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


def test_only_heating_joins(home):
    _settle(home, LIVING)
    assert home._ac_start_budget_w("study", "cooling", 0) == 2100.0


def test_learned_joins_override_the_share(home):
    _settle(home, LIVING)
    home._start_power.load_state({"study:join": [600.0, 700.0, 650.0]})
    assert home._ac_start_budget_w("study", "heating", 0) == pytest.approx(700.0 * 1.1)


def test_without_any_estimate_it_still_refuses(hass, mock_config_entry):
    coordinator, budget = _home(hass, mock_config_entry, cap=0, estimate=0.0)
    _settle(coordinator, LIVING)
    assert coordinator._ac_start_budget_w("study", "heating", 0) == 0.0
    assert not budget.request_heat_pump("study", 0.0, False)
    assert budget.denial("study") == "estimate_missing"


def test_a_room_with_two_heads_pays_the_solo_price(hass, mock_config_entry):
    coordinator, _ = _home(hass, mock_config_entry, cap=0, estimate=2100.0)
    room = coordinator.hass.data["roommind"]["store"].get_room("study")
    two_heads = {**room, "devices": [*room["devices"], {"entity_id": "climate.study_2", "type": "ac", "role": "auto"}]}
    _settle(coordinator, LIVING)
    with patch.object(coordinator.hass.data["roommind"]["store"], "get_room", return_value=two_heads):
        assert coordinator._ac_start_budget_w("study", "heating", 0) == 2100.0


@pytest.mark.parametrize(
    ("state", "action", "watts", "evidence"),
    [
        ("heat", None, 950.0, True),
        ("heat", None, 20.0, False),  # Fan only on a 20-99 W reading: idle compressor
        ("heat", None, None, False),  # Lost or stale reading: unknown
        ("heat", "idle", 950.0, False),
        ("heat", "heating", None, True),
        ("heat", "preheating", 950.0, False),  # Defrost or warm-up: no proof the compressor heats
        ("off", None, 950.0, False),
        ("auto", None, 150.0, True),
    ],
)
def test_running_evidence(state, action, watts, evidence):
    from custom_components.roommind.coordinator import RoomMindCoordinator

    attributes = {} if action is None else {"hvac_action": action}
    unit = SimpleNamespace(state=state, attributes=attributes)
    assert RoomMindCoordinator._has_running_evidence(unit, watts) is evidence


def test_3_dec_studio_joins_the_settled_sala(hass, mock_config_entry):
    """08:10-09:21: the living-room AC ran steadily, the house drew about 1.6 of 3.3 kW, and the
    study waited because a cold start was priced at 2.1 kW. As a join it fits."""
    coordinator, budget = _home(hass, mock_config_entry, cap=0, estimate=2123.0)
    budget._available = 1700.0
    assert not budget.request_heat_pump("study", coordinator._ac_start_budget_w("study", "heating", 0), False)
    budget.end_cycle()
    _settle(coordinator, LIVING)
    assert budget.request_heat_pump("study", coordinator._ac_start_budget_w("study", "heating", 0), False)


def test_a_peer_still_in_heat_but_idle_is_no_join(home):
    """The mode stays heat while the compressor rests: the next start needs solo headroom."""
    _settle(home, LIVING)
    idle = SimpleNamespace(state="heat", attributes={"hvac_action": "idle"})
    get = home.hass.states.get.side_effect
    home.hass.states.get.side_effect = lambda e: idle if e == LIVING else get(e)
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0


def test_a_break_in_the_run_needs_five_new_minutes(home):
    _settle(home, LIVING)
    idle = SimpleNamespace(state="heat", attributes={"hvac_action": "idle"})
    get = home.hass.states.get.side_effect
    home.hass.states.get.side_effect = lambda e: idle if e == LIVING else get(e)
    home._ac_start_budget_w("study", "heating", 0)  # Seen idle while pricing
    home.hass.states.get.side_effect = get  # Heating again before the next cycle
    assert home._ac_start_budget_w("study", "heating", 0) == 2100.0
