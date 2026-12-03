"""Rooms with several AC heads reserve per head (HS20-01); _refusal decides like before."""

import importlib.util
import subprocess
import sys

import pytest

from custom_components.roommind.managers import power_budget_manager as module

from .test_power_budget_starts import House

A, B = "climate.sala_a", "climate.sala_b"


@pytest.fixture
def house(monkeypatch):
    house = House(monkeypatch)
    house.cycle(watts=1000)  # 3000 W free
    return house


def _start(house, watts, head, load="sala"):
    granted = house.budget.request_heat_pump(load, watts, False, restart=True, entity_id=head)
    if granted:
        house.budget.start(load, head)
    return granted


def test_a_second_head_sees_the_first_heads_pending_start(house):
    assert _start(house, 2000, A)
    house.cycle({"sala": 2000}, watts=1001)  # The meter moved, without the start yet
    assert not _start(house, 1400, B)
    assert house.budget.denial("sala") == "insufficient_power"


def test_a_second_head_waits_for_the_meter_after_the_first(house):
    assert _start(house, 1000, A)
    house.cycle({"sala": 1000})
    assert not _start(house, 1000, B)
    assert house.budget.denial("sala") == "start_in_progress"
    assert house.budget.stagger_reason("sala", A) is None  # Its own start


def test_head_parts_add_up_and_a_repeat_replaces_only_its_own(house):
    assert _start(house, 1000, A)
    house.cycle({"sala": 1000}, watts=1001)
    assert _start(house, 1200, B)
    start = house.budget._starts["sala"]
    assert (start.watts, start.parts) == (2200, {A: 1000, B: 1200})
    last = house.budget._last_start
    house.cycle({"sala": 2200}, watts=1002)
    assert _start(house, 900, A)
    assert house.budget._starts["sala"].parts == {A: 900, B: 1200}
    assert house.budget._last_start == last  # The same head again keeps its turn


def test_a_start_without_a_head_never_lowers_the_heads_parts(house):
    assert _start(house, 1000, A)
    house.cycle({"sala": 1000}, watts=1001)
    assert _start(house, 1200, B)
    assert house.budget.request_heat_pump("sala", 300, False, restart=True)
    house.budget.start("sala")
    assert house.budget._starts["sala"].watts == 2500  # "" part added, nothing replaced


def test_a_start_of_several_heads_is_not_shrunk_by_the_meter(house):
    assert _start(house, 1000, A)
    house.cycle({"sala": 1000}, watts=1001)
    assert _start(house, 1200, B)
    house.cycle({"sala": 2200}, watts=3200, measured={"sala": [(2200, house.now)]})
    assert house.budget._starts["sala"].reserved == 2200


def test_one_at_a_time_holds_the_rooms_other_head(house):
    house.cycle(watts=1000, one_at_a_time=True)
    assert _start(house, 1000, A)
    house.cycle({"sala": 1000}, one_at_a_time=True)
    house.budget._last_start = None  # Only the one-at-a-time rule left to hold it
    assert not _start(house, 1000, B)
    assert house.budget.denial("sala") == "start_in_progress"


def test_would_admit_changes_nothing(house):
    assert house.budget.would_admit("sala", 1000)
    assert house.budget.granted("sala") is None and house.budget.denial("sala") is None
    assert not house.budget.would_admit("sala", 5000)


# --- Same decisions as the released manager, for rooms without heads --------------------


def _released_module():
    source = subprocess.run(
        ["git", "show", "v1.30.0:custom_components/roommind/managers/power_budget_manager.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    name = "custom_components.roommind.managers._pbm_released"
    spec = importlib.util.spec_from_loader(name, loader=None)
    released = importlib.util.module_from_spec(spec)
    released.__package__ = "custom_components.roommind.managers"
    sys.modules[name] = released  # dataclasses look their module up while the class is built
    exec(compile(source, "pbm_released.py", "exec"), released.__dict__)
    return released


SCENARIOS = {
    "free": [],
    "estimate_missing": [("ask", "sala", 0)],
    "stagger": [("start", "camera", 1000), ("cycle", {"camera": 1000}, None)],
    "insufficient": [("start", "camera", 2500), ("cycle", {"camera": 2500}, 1001)],
    "priority": [("priority", "camera")],
    "no_reading": [("stale",)],
    "no_reading_lenient": [("lenient",), ("stale",)],
    "one_at_a_time": [("start", "camera", 500), ("cycle", {"camera": 500}, None, True), ("forget_stagger",)],
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
@pytest.mark.parametrize("watts", [0, 800, 2900])
def test_decisions_match_the_released_manager(monkeypatch, scenario, watts):
    released = _released_module()
    results = []
    for mod in (module, released):
        house = House(monkeypatch)
        monkeypatch.setattr(mod, "monotonic", lambda h=house: h.seconds)
        monkeypatch.setattr(mod, "utcnow", lambda h=house: h.now)
        house.budget = mod.PowerBudgetManager()
        house.cycle(watts=1000)
        for step in SCENARIOS[scenario]:
            if step[0] == "start":
                house.start(step[1], step[2])
            elif step[0] == "cycle":
                house.cycle(step[1], watts=step[2], one_at_a_time=len(step) > 3)
            elif step[0] == "priority":
                house.budget.prioritize(step[1], ("heat",))
                house.budget.set_priority_waiting(step[1], True)
            elif step[0] == "stale":
                house.watts = "unavailable"
                house.cycle()
            elif step[0] == "lenient":
                house.settings["power_budget_unavailable_behavior"] = "allow"
            elif step[0] == "forget_stagger":
                house.budget._last_start = None
        admit = house.budget.would_admit("sala", watts) if mod is module else None
        granted = house.budget.request_heat_pump("sala", watts, False)
        assert admit in (None, granted)
        results.append((granted, house.budget.denial("sala"), house.budget.granted("sala")))
    assert results[0] == results[1]
