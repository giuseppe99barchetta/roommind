"""Starts stay reserved until the house meter shows them, across control cycles."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.roommind.managers import power_budget_manager as module
from custom_components.roommind.managers.power_budget_manager import PowerBudgetManager


class House:
    """A 4000 W limit, a consumption meter and a clock the tests move."""

    def __init__(self, monkeypatch, **settings):
        self.seconds = 1000.0
        self.epoch = datetime(2026, 11, 30, 12, tzinfo=UTC)
        self.watts = 1000.0
        self.reported = self.now
        monkeypatch.setattr(module, "monotonic", lambda: self.seconds)
        monkeypatch.setattr(module, "utcnow", lambda: self.now)
        self.settings = {
            "power_budget_enabled": True,
            "power_sensor": "sensor.house",
            "power_sensor_mode": "consumption",
            "power_budget_max_watts": 4000,
            **settings,
        }
        self.hass = SimpleNamespace(states=SimpleNamespace(get=lambda _eid: self.state))
        self.budget = PowerBudgetManager()

    @property
    def now(self):
        return self.epoch + timedelta(seconds=self.seconds)

    @property
    def state(self):
        return SimpleNamespace(
            state=str(self.watts), attributes={"unit_of_measurement": "W"}, last_reported=self.reported
        )

    def cycle(self, running=None, *, after=30, watts=None, **kwargs):
        """Move the clock, report the meter if it has a new value, and begin a cycle."""
        self.seconds += after
        if watts is not None:
            self.watts, self.reported = watts, self.now
        self.budget.begin_cycle(self.hass, self.settings, running or {}, **kwargs)

    def start(self, load, watts):
        granted = self.budget.request_heat_pump(load, watts, False)
        self.budget.start(load)
        return granted


@pytest.fixture
def house(monkeypatch):
    house = House(monkeypatch)
    house.cycle(watts=1000)  # 3000 W free
    return house


def test_a_second_ac_cannot_start_before_the_meter_shows_the_first(house):
    assert house.start("sala", 2000)
    house.cycle({"sala": 2000})  # On, but the meter still reads 1000 W
    assert not house.budget.request_heat_pump("studio", 1400, False)
    assert house.budget.denial("studio") == "insufficient_power"
    assert house.budget.request_heat_pump("camera", 900, False)


def test_a_sent_start_counts_before_the_ac_reports_on(house):
    assert house.start("sala", 2000)
    house.cycle()  # The cloud still says off
    assert not house.budget.request_heat_pump("studio", 1400, False)
    assert house.budget.request_heat_pump("sala", 2000, False)  # Its own start is not charged twice
    assert house.budget.status().reserved_watts == 2000


def test_a_sent_start_is_checked_again_with_less_power(house):
    """It may have been turned off in between, for example by a hold."""
    house.start("sala", 2000)
    house.cycle(watts=3500)
    assert not house.budget.request_heat_pump("sala", 2000, False)


def test_a_repeated_start_is_reserved_once(house):
    house.start("sala", 1400)
    house.cycle(watts=1000, one_at_a_time=True)
    assert house.budget.request_heat_pump("sala", 1400, False)
    assert house.budget.status().reserved_watts == 1400
    assert house.budget.request_heat_pump("studio", 1400, False)


def test_its_own_start_does_not_make_a_load_wait(house):
    house.start("sala", 1400)
    house.cycle(one_at_a_time=True)
    assert house.budget.request_heat_pump("sala", 1400, False)


def test_a_start_that_never_happens_is_given_back(house):
    house.start("sala", 2000)
    house.cycle(after=119, watts=1000)
    assert house.budget.status().reserved_watts == 2000
    house.cycle(after=1, watts=1000)
    assert house.budget.status().reserved_watts == 0


def test_a_grant_without_a_command_ends_with_its_cycle(house):
    assert house.budget.request_heat_pump("sala", 2000, False)
    assert house.budget.status().reserved_watts == 2000
    house.budget.end_cycle()
    assert house.budget.status().reserved_watts == 0
    house.budget.start("sala")  # Nothing was granted any more
    assert house.budget.status().reserved_watts == 0


def test_a_start_roommind_did_not_send_is_reserved_too(house):
    house.cycle({"sala": 2000})
    assert house.budget.status().reserved_watts == 2000


def test_loads_already_on_at_the_first_reading_are_not_starts(monkeypatch):
    house = House(monkeypatch)
    house.cycle({"sala": 2000}, watts=2500)
    assert house.budget.status().reserved_watts == 0
    assert house.budget.request_heat_pump("studio", 1400, False)


def test_an_unavailable_ac_is_neither_stopped_nor_started(monkeypatch):
    house = House(monkeypatch)
    house.cycle({"sala": 2000}, watts=2500)
    house.cycle({}, unknown={"sala"}, watts=2500)
    house.cycle({"sala": 2000}, watts=2500)
    assert house.budget.status().reserved_watts == 0


def test_an_ac_that_comes_back_running_after_being_off_is_a_start(house):
    house.cycle({}, unknown={"sala"}, watts=1000)
    house.cycle({"sala": 2000}, watts=1000)
    assert house.budget.status().reserved_watts == 2000


def test_an_open_start_survives_an_unavailable_ac(house):
    house.start("sala", 2000)
    house.cycle({"sala": 2000})
    for _ in range(6):
        house.cycle({}, unknown={"sala"}, watts=1000)
    assert house.budget.status().reserved_watts == 2000


def test_a_restart_is_a_new_start_and_needs_admission(house):
    house.start("sala", 2000)
    house.cycle({"sala": 2000})
    house.cycle({}, watts=3500)
    assert not house.budget.request_heat_pump("sala", 2000, False)
    house.cycle({"sala": 2000}, watts=1000)
    house.cycle({"sala": 2000}, after=580, watts=1000)  # Over ten minutes after the first start only
    assert house.budget.status().reserved_watts == 2000


def test_a_reservation_never_outlives_ten_minutes(house):
    house.start("sala", 2000)
    house.cycle({"sala": 2000}, after=599, watts=1000)
    assert house.budget.status().reserved_watts == 2000
    house.cycle({"sala": 2000}, after=1, watts=1000)
    assert house.budget.status().reserved_watts == 0


def measured(house, watts, *, ago=0):
    return {"sala": [(watts, house.now - timedelta(seconds=ago))]}


def test_the_reservation_shrinks_when_ac_and_meter_agree(house):
    house.start("sala", 2000)
    house.seconds += 60
    power = measured(house, 1200)
    house.cycle({"sala": 2000}, watts=2200, measured=power)
    assert house.budget.status().reserved_watts == 800
    house.cycle({"sala": 2000}, watts=1500, measured=power)  # A later dip does not reopen it
    assert house.budget.status().reserved_watts == 800


@pytest.mark.parametrize("case", ["no_ac_power", "old_ac_power", "old_meter", "no_rise", "other_load"])
def test_the_reservation_stays_without_proof(house, case):
    house.start("sala", 2000)
    old = measured(house, 1200, ago=1)
    house.seconds += 60
    power = {"no_ac_power": {}, "old_ac_power": old, "other_load": measured(house, 0)}.get(case, measured(house, 1200))
    watts = {"old_meter": None, "no_rise": 1000}.get(case, 2200)
    house.cycle({"sala": 2000}, watts=watts, measured=power)
    assert house.budget.status().reserved_watts == 2000


def test_the_meter_must_report_after_the_ac_power_changed(house):
    house.start("sala", 2000)
    house.cycle({"sala": 2000}, watts=2200)  # Something else may have raised it
    house.seconds += 30
    house.cycle({"sala": 2000}, measured=measured(house, 1200))
    assert house.budget.status().reserved_watts == 2000


def test_a_later_grant_clears_the_refusal(house):
    assert not house.budget.request_heat_pump("sala", 0, False)
    assert house.budget.request_heat_pump("sala", 500, False)
    assert house.budget.denial("sala") is None


def test_a_repeated_request_keeps_its_grant(house):
    assert house.budget.request_heat_pump("sala", 2000, False)
    assert house.budget.request_heat_pump("sala", 2000, False)
    assert house.budget.status().reserved_watts == 2000


def test_two_open_starts_keep_their_full_reservations(house):
    house.start("sala", 1500)
    house.start("studio", 1000)
    house.seconds += 60
    house.cycle({"sala": 1500, "studio": 1000}, watts=2200, measured=measured(house, 1200))
    assert house.budget.status().reserved_watts == 2500


def test_during_recovery_the_next_start_waits_for_a_newer_reading(house):
    house.cycle(watts=1000, one_at_a_time=True)
    assert house.start("camera", 500)
    assert not house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") == "start_in_progress"
    house.cycle({"camera": 500}, one_at_a_time=True)  # Same reading as before
    assert not house.budget.request_heat_pump("studio", 500, False)
    house.cycle({"camera": 500}, watts=1000, one_at_a_time=True)
    assert house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") is None


def test_outside_recovery_starts_that_fit_go_together(house):
    assert house.start("camera", 500)
    assert house.start("studio", 500)


def test_an_unstarted_grant_does_not_take_the_recovery_turn(house):
    house.cycle(watts=1000, one_at_a_time=True)
    assert house.budget.request_heat_pump("camera", 500, False)
    assert house.budget.request_heat_pump("studio", 500, False)


def test_a_refresh_inside_a_cycle_keeps_its_grants(house):
    assert house.budget.request_heat_pump("sala", 2000, False)
    house.budget.refresh(house.hass, house.settings, {})
    assert not house.budget.request_heat_pump("studio", 1400, False)


def test_an_identical_but_recent_reading_is_valid(house):
    house.cycle(after=600, watts=1000)
    assert house.budget.request_heat_pump("sala", 2000, False)


def test_each_refusal_has_its_own_reason(house):
    assert not house.budget.request_heat_pump("sala", 0, False)
    assert house.budget.denial("sala") == "estimate_missing"
    house.cycle(after=200)
    assert not house.budget.request_heat_pump("sala", 500, False)
    assert house.budget.denial("sala") == "reading_stale"
    house.cycle(watts="unavailable")
    assert not house.budget.request_heat_pump("sala", 500, False)
    assert house.budget.denial("sala") == "reading_missing"
    house.cycle(watts=1000)
    assert house.budget.denial("sala") is None


def test_turning_the_budget_off_forgets_every_start(house):
    house.start("sala", 2000)
    house.settings["power_budget_enabled"] = False
    house.cycle({"sala": 2000})
    house.settings["power_budget_enabled"] = True
    house.cycle({"sala": 2000}, watts=3000)
    assert house.budget.status().reserved_watts == 0
