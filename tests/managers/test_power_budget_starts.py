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
        self.reported = self.changed = self.now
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
            state=str(self.watts),
            attributes={"unit_of_measurement": "W"},
            last_reported=self.reported,
            last_changed=self.changed,
        )

    def cycle(self, running=None, *, after=30, watts=None, **kwargs):
        """Move the clock, report the meter (a new value or the same one again), and begin a cycle."""
        self.seconds += after
        if watts is not None:
            if watts != self.watts:
                self.changed = self.now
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
    assert house.budget.denial("studio") == "start_in_progress"
    house.cycle({"sala": 2000}, watts=1001)  # A new value, still without the start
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
    house.cycle(watts=1001, one_at_a_time=True)
    assert house.budget.request_heat_pump("sala", 1400, False)
    assert house.budget.status().reserved_watts == 1400
    assert house.budget.request_heat_pump("studio", 1400, False)


def test_its_own_start_does_not_make_a_load_wait(house):
    house.start("sala", 1400)
    house.cycle(one_at_a_time=True)
    assert house.budget.request_heat_pump("sala", 1400, False)


def test_a_start_that_never_happens_is_given_back(house):
    """Kept as long as its group slot (180 s): the device may still show it late."""
    house.start("sala", 2000)
    house.cycle(after=179, watts=1000)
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
    house.cycle({"sala": 2000}, watts=1900, measured=power)  # A small dip does not reopen it
    assert house.budget.status().reserved_watts == 800
    house.cycle({"sala": 2000}, watts=1300, measured=power)  # A sudden drop is reserved on top
    assert house.budget.status().reserved_watts == 800 + 900


@pytest.mark.parametrize("case", ["no_ac_power", "old_ac_power", "old_meter", "no_rise", "other_load"])
def test_the_reservation_stays_without_proof(house, case):
    house.start("sala", 2000)
    old = measured(house, 1200, ago=1)
    house.seconds += 60
    power = {"no_ac_power": {}, "old_ac_power": old, "other_load": measured(house, 0)}.get(case, measured(house, 1200))
    watts = {"old_meter": None, "no_rise": 999}.get(case, 2200)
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
    house.cycle({"camera": 500}, watts=1000, one_at_a_time=True)  # The same value, published again
    assert not house.budget.request_heat_pump("studio", 500, False)
    house.cycle({"camera": 500}, watts=1001, one_at_a_time=True)
    assert house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") is None


def test_starts_that_fit_still_go_one_at_a_time(house):
    """Three heads started together once tripped the supply: power that fits is not enough."""
    assert house.start("camera", 500)
    assert not house.start("studio", 500)
    assert house.budget.denial("studio") == "start_in_progress"


def test_the_first_grant_of_a_cycle_holds_back_the_next(house):
    house.cycle(watts=1000, one_at_a_time=True)
    assert house.budget.request_heat_pump("camera", 500, False)
    assert not house.budget.request_heat_pump("studio", 500, False)
    house.budget.end_cycle()  # Never sent: the next cycle is free again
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


def test_a_republished_value_does_not_shrink_a_reservation(house):
    """Seen on a real meter: a value from before the AC power changed got a newer report time."""
    house.start("sala", 2000)
    house.cycle({"sala": 2000}, watts=2200)
    house.seconds += 5
    power = measured(house, 1200)
    house.cycle({"sala": 2000}, watts=2200, measured=power)
    assert house.budget.status().reserved_watts == 2000
    house.cycle({"sala": 2000}, watts=2210, measured=power)
    assert house.budget.status().reserved_watts == 800


def test_the_same_value_after_an_outage_is_not_new(house):
    house.cycle(watts=1000, one_at_a_time=True)
    house.start("camera", 500)
    house.cycle({"camera": 500}, watts="unavailable", one_at_a_time=True)
    house.cycle({"camera": 500}, watts=1000, one_at_a_time=True)
    assert not house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") == "start_in_progress"


@pytest.fixture
def heating(monkeypatch):
    """One AC has run for a while, so it has no start reservation."""
    house = House(monkeypatch)
    house.cycle({"studio": 1400}, watts=1500)
    return house


def reserved(house):
    return house.budget.status().reserved_watts


def test_a_sudden_drop_stays_reserved_while_an_ac_is_on(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    assert reserved(heating) == 800
    assert heating.budget.request_heat_pump("sala", 2500, False)
    assert not heating.budget.request_heat_pump("camera", 100, False)


def test_a_value_that_stayed_the_same_for_long_is_still_compared(heating):
    for _ in range(10):
        heating.cycle({"studio": 1400}, after=60, watts=1500)
    heating.cycle({"studio": 1400}, after=60, watts=700)
    assert reserved(heating) == 800


def test_a_value_from_before_a_long_outage_is_not_compared(heating):
    for _ in range(4):
        heating.cycle({"studio": 1400}, after=60, watts="unavailable")
    heating.cycle({"studio": 1400}, after=60, watts=700)
    assert reserved(heating) == 0


def test_an_ac_that_just_turned_on_did_not_cause_the_drop(monkeypatch):
    house = House(monkeypatch)
    house.cycle(watts=2000)
    house.cycle({"studio": 1400}, watts=700)
    assert reserved(house) == 1400  # Only its own start


def test_a_drop_ends_ten_minutes_after_it_happened(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.cycle({"studio": 1400}, after=599, watts=690)
    assert reserved(heating) == 800
    heating.cycle({"studio": 1400}, after=1, watts=700)
    assert reserved(heating) == 0


def test_small_changes_and_slow_declines_are_not_drops(heating):
    for watts in (1250, 1500, 1101, 1101):
        heating.cycle({"studio": 1400}, after=60, watts=watts)
        assert reserved(heating) == 0
    for watts in (900, 700, 500):
        heating.cycle({"studio": 1400}, after=170, watts=watts)
        assert reserved(heating) == 0


def test_a_drop_split_over_two_readings_counts_once(heating):
    heating.cycle({"studio": 1400}, after=60, watts=1200)
    heating.cycle({"studio": 1400}, after=60, watts=700)
    assert reserved(heating) == 800
    heating.cycle({"studio": 1400}, after=60, watts=690)
    assert reserved(heating) == 800


def test_a_republished_value_is_not_a_second_drop(heating):
    for _ in range(3):
        heating.cycle({"studio": 1400}, after=30, watts=700)
    assert reserved(heating) == 800


def test_a_rise_uses_up_the_reserved_drop(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.cycle({"studio": 1400}, after=60, watts=1200)
    assert reserved(heating) == 300
    heating.cycle({"studio": 1400}, after=60, watts=1500)
    assert reserved(heating) == 0


def test_two_drops_add_up_and_a_rise_reduces_the_total_once(heating):
    both = {"studio": 1400, "sala": 2000}
    heating.cycle(both, after=60, watts=2900)
    heating.cycle(both, after=601, watts=2900)  # The second start is over
    heating.cycle(both, after=60, watts=2100)
    heating.cycle(both, after=60, watts=1000)
    assert reserved(heating) == 1900
    heating.cycle(both, after=60, watts=1500)
    assert reserved(heating) == 1400


def test_a_drop_above_the_limit_counts_in_full(heating):
    heating.cycle({"studio": 1400}, after=60, watts=4500)
    heating.cycle({"studio": 1400}, after=60, watts=3300)
    assert reserved(heating) == 1200


def test_a_new_start_does_not_use_up_the_drop(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.start("camera", 500)
    both = {"studio": 1400, "camera": 500}
    heating.seconds += 30
    power = {"camera": [(500, heating.now)]}
    heating.cycle(both, after=30, watts=1200, measured=power)
    assert reserved(heating) == 1300  # The meter cannot tell which of them it shows


def test_a_managed_load_that_stops_explains_the_drop(heating):
    both = {"studio": 1400, "sala": 1000}
    heating.cycle(both, after=60, watts=2500)
    heating.cycle(both, after=601, watts=2500)
    heating.cycle({"studio": 1400}, after=30)
    heating.cycle({"studio": 1400}, after=60, watts=1600)
    assert reserved(heating) == 0


def test_a_stopped_load_explains_only_its_own_power_once(heating):
    both = {"studio": 1400, "dehumidifier:switch.d": 250}
    heating.cycle(both, after=60, watts=1750)
    heating.cycle(both, after=601, watts=1750)
    heating.cycle({"studio": 1400}, after=60, watts=700)
    assert reserved(heating) == 800
    heating.cycle({"studio": 1400}, after=60, watts=200)
    assert reserved(heating) == 1300


def test_an_old_stop_explains_nothing(heating):
    both = {"studio": 1400, "sala": 1000}
    heating.cycle(both, after=60, watts=1500)
    heating.cycle(both, after=601, watts=1500)
    heating.cycle({"studio": 1400}, after=30, watts=1501)
    heating.cycle({"studio": 1400}, after=181, watts=1500)
    heating.cycle({"studio": 1400}, after=30, watts=700)
    assert reserved(heating) == 800


@pytest.mark.parametrize("running", [{}, {"dehumidifier:switch.d": 250}])
def test_a_drop_without_an_ac_on_is_free_power(monkeypatch, running):
    house = House(monkeypatch)
    house.cycle(running, watts=2000)
    house.cycle(running, after=60, watts=700)
    assert reserved(house) == 0


def test_the_reserved_drop_ends_when_the_last_ac_turns_off(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.cycle({}, after=30, unknown={"studio"})  # Unavailable is not off
    assert reserved(heating) == 800
    heating.cycle({}, after=30)
    assert reserved(heating) == 0


def test_a_settings_change_is_not_a_drop(heating):
    heating.settings["power_budget_max_watts"] = 6000
    heating.cycle({"studio": 1400}, after=60, watts=1501)
    assert reserved(heating) == 0


def test_the_first_real_overlap_is_refused(monkeypatch):
    """2026-11-30: one AC paused, its power looked free and a second AC started."""
    house = House(monkeypatch, power_budget_max_watts=3100)
    house.cycle(watts=485)
    assert house.start("studio", 1374.1)
    house.cycle({"studio": 1374.1})
    assert not house.budget.request_heat_pump("sala", 1964.3, False)
    for watts in (506, 1226, 1384, 1500, 1549, 1497, 1449, 1454, 678, 595):
        house.cycle({"studio": 1374.1}, after=61, watts=watts)
        assert not house.budget.request_heat_pump("sala", 1964.3, False)
    house.cycle({"studio": 1374.1}, after=15, watts=595)  # The start reservation is over
    assert reserved(house) == 776
    assert not house.budget.request_heat_pump("sala", 1964.3, False)
    assert house.budget.denial("sala") == "insufficient_power"


def test_two_acs_can_run_together_at_a_steady_low_load(heating):
    for _ in range(20):
        for watts in (710, 700):
            heating.cycle({"studio": 1400}, after=60, watts=watts)
    assert heating.budget.request_heat_pump("sala", 1964, False)


def test_an_outside_start_in_the_same_cycle_does_not_use_up_the_drop(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.cycle({"studio": 1400, "camera": 500}, after=60, watts=1200)
    assert reserved(heating) == 800 + 500


def test_no_more_is_reserved_than_the_running_acs_can_use(heating):
    """An oven that turns off looks the same on the meter."""
    heating.cycle({"studio": 1400}, after=60, watts=3500)
    heating.cycle({"studio": 1400}, after=60, watts=1500)
    assert reserved(heating) == 1400
    heating.cycle({"studio": 1400}, after=60, watts=600)
    assert reserved(heating) == 1400


def test_an_ac_without_an_estimate_has_no_such_limit(heating):
    heating.cycle({"studio": 0}, after=60, watts=3500)
    heating.cycle({"studio": 0}, after=60, watts=1500)
    assert reserved(heating) == 2000


def test_a_new_report_of_an_older_value_proves_nothing(house):
    """The value changed before the AC power did, but both are first seen in the same cycle."""
    house.start("sala", 2000)
    house.seconds += 5
    house.watts, house.changed = 2200, house.now
    house.seconds += 5
    power = measured(house, 1200)
    house.seconds += 5
    house.reported = house.now
    house.cycle({"sala": 2000}, after=0, measured=power)
    assert reserved(house) == 2000


def test_turning_the_budget_off_forgets_drops(heating):
    heating.cycle({"studio": 1400}, after=60, watts=700)
    heating.settings["power_budget_enabled"] = False
    heating.cycle({"studio": 1400})
    heating.settings["power_budget_enabled"] = True
    heating.cycle({"studio": 1400}, watts=690)
    assert reserved(heating) == 0


def test_a_small_unexplained_rest_is_not_reserved(heating):
    both = {"studio": 1400, "sala": 700}
    heating.cycle(both, after=60, watts=1900)
    heating.cycle(both, after=601, watts=1900)
    heating.cycle({"studio": 1400}, after=60, watts=900)  # 300 W more than sala explains
    assert reserved(heating) == 0


def test_restarting_a_paused_compressor_is_checked_although_its_ac_is_on(house):
    house.cycle({"camera": 1300}, watts=3000)
    assert house.budget.request_heat_pump("camera", 1300, True)  # On already: nothing to check
    assert not house.budget.request_heat_pump("camera", 1300, True, restart=True)
    assert house.budget.denial("camera") == "insufficient_power"
    house.cycle({"camera": 1300}, watts=1000)
    assert house.budget.request_heat_pump("camera", 1300, True, restart=True)
    house.budget.start("camera")
    house.cycle({"camera": 1300})
    assert not house.budget.request_heat_pump("sala", 2000, False)


def test_a_restart_needs_no_check_without_a_budget(monkeypatch):
    house = House(monkeypatch, power_budget_enabled=False)
    house.cycle({"camera": 1300}, watts=9000)
    assert house.budget.request_heat_pump("camera", 1300, True, restart=True)
    assert house.budget.status().reserved_watts == 0


def test_an_ac_that_was_unavailable_at_startup_and_returns_on_is_not_a_start(monkeypatch):
    home = House(monkeypatch)
    home.cycle(watts=1000, unknown={"camera"})
    home.cycle({"camera": 1700})
    assert home.budget.status().reserved_watts == 0
    assert home.budget.request_heat_pump("sala", 2000, False)


def test_a_later_start_of_an_ac_unavailable_at_startup_is_reserved(monkeypatch):
    home = House(monkeypatch)
    home.cycle(watts=1000, unknown={"camera"})
    home.cycle(unknown={"camera"})
    home.cycle()  # Available and off
    home.cycle({"camera": 1700})
    assert home.budget.status().reserved_watts == 1700


def test_a_sent_start_of_an_ac_unavailable_at_startup_stays_reserved(monkeypatch):
    home = House(monkeypatch)
    home.cycle(watts=1000, unknown={"camera"})
    home.start("camera", 1700)
    home.cycle({"camera": 1700})
    assert home.budget.status().reserved_watts == 1700


def test_a_waiting_manual_request_goes_before_smaller_starts(house):
    house.budget.prioritize("studio", ("21",))
    house.cycle(watts=3000)
    assert not house.budget.request_heat_pump("camera", 300, False)
    assert house.budget.denial("camera") == "manual_priority"
    assert not house.budget.request_heat_pump("camera", 300, True, restart=True)
    assert not house.budget.request_heat_pump("dehumidifier:switch.x", 250, False)
    assert house.budget.request_heat_pump("sala", 1300, True)  # On already
    assert not house.budget.request_heat_pump("studio", 1400, False)
    assert house.budget.denial("studio") == "insufficient_power"
    house.cycle(watts=1000)
    assert house.budget.request_heat_pump("studio", 1400, False)


def test_a_manual_request_never_bypasses_the_budget(house):
    house.start("sala", 2000)
    house.budget.prioritize("studio", ())
    house.cycle({"sala": 2000})
    assert not house.budget.request_heat_pump("studio", 1400, False)


def test_a_manual_request_that_is_not_waiting_blocks_nobody(house):
    house.budget.prioritize("studio", ())
    house.budget.set_priority_waiting("studio", False)
    assert house.budget.request_heat_pump("camera", 300, False)
    assert house.budget.priorities() == ["studio"]


def test_manual_requests_queue_in_order_and_repeating_one_keeps_its_place(house):
    house.budget.prioritize("studio", ("20",))
    house.budget.prioritize("sala", ())
    house.budget.prioritize("studio", ("21",))
    assert house.budget.priorities() == ["studio", "sala"]
    assert not house.budget.request_heat_pump("sala", 300, False)
    assert house.budget.denial("sala") == "manual_priority"
    assert house.budget.request_heat_pump("studio", 300, False)
    house.budget.release_priority("studio")
    house.budget.end_cycle()
    assert house.budget.request_heat_pump("sala", 300, False)


def test_a_manual_request_ends_when_its_ac_is_on_or_after_30_minutes(house):
    house.budget.prioritize("studio", ())
    house.cycle({"studio": 1400})
    assert house.budget.priorities() == []
    house.budget.prioritize("studio", ())  # On already: it needs no priority
    assert house.budget.priorities() == []
    house.cycle()
    house.budget.prioritize("studio", ())
    house.cycle(after=1799)
    assert house.budget.priorities() == ["studio"]
    house.cycle(after=1)
    assert house.budget.priorities() == []


def test_without_a_budget_there_is_no_manual_priority(monkeypatch):
    home = House(monkeypatch, power_budget_enabled=False)
    home.cycle()
    home.budget.prioritize("studio", ())
    assert home.budget.priorities() == []
    home.settings["power_budget_enabled"] = True
    home.cycle(watts=1001)
    home.budget.prioritize("studio", ())
    home.settings["power_budget_enabled"] = False
    home.cycle()
    assert home.budget.priorities() == []


def test_an_unchanged_meter_holds_the_next_start_until_the_longest_wait(house):
    assert house.start("sala", 500)
    for _ in range(9):
        house.cycle(watts=1000)  # Published again, the same value
        assert not house.budget.request_heat_pump("studio", 500, False)
        assert house.budget.denial("studio") == "start_in_progress"
    house.cycle(after=31, watts=1000)  # 300 s after the start
    assert house.budget.request_heat_pump("studio", 500, False)


def test_a_meter_value_from_before_the_start_does_not_count(house):
    assert house.start("sala", 500)
    house.seconds += 30
    house.watts, house.changed, house.reported = 1001, house.now - timedelta(seconds=60), house.now
    house.budget.begin_cycle(house.hass, house.settings, {})
    assert not house.budget.request_heat_pump("studio", 500, False)
    house.cycle(watts=1002)
    assert house.budget.request_heat_pump("studio", 500, False)


def test_without_a_reading_and_permissive_starts_are_spaced(monkeypatch):
    house = House(monkeypatch, power_budget_unavailable_behavior="allow")
    house.watts = "unavailable"
    house.cycle()
    assert house.start("sala", 500)
    house.cycle(after=299)
    assert not house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") == "start_in_progress"
    house.cycle(after=1)
    assert house.budget.request_heat_pump("studio", 500, False)


def test_a_start_seen_on_a_device_holds_back_the_next(house):
    house.cycle({})
    house.cycle({"sala": 1200})  # Switched on with its remote
    assert not house.budget.request_heat_pump("studio", 500, False)
    assert house.budget.denial("studio") == "start_in_progress"


def test_a_head_started_by_remote_in_a_running_room_holds_back_the_next(house):
    house.cycle({"sala": 1200}, watts=1001)
    house.budget.note_start("sala", "climate.sala_2")  # A second head of the running room
    assert not house.budget.request_heat_pump("studio", 500, False)


def test_an_unconfirmed_start_keeps_its_power_while_its_slot_lasts(house):
    """At 130 s a changed meter lets the turn go, but the first head may still start."""
    house.watts = 2000
    house.cycle(watts=2000)
    assert house.start("sala", 1500)
    house.cycle(after=130, watts=2001)
    assert house.budget.status().reserved_watts == 1500
    assert not house.budget.request_heat_pump("studio", 1000, False)
    assert house.budget.denial("studio") == "insufficient_power"


def test_during_recovery_an_unchanged_meter_holds_the_next_start_at_most_five_minutes(house):
    house.cycle(watts=1000, one_at_a_time=True)
    assert house.start("camera", 500)
    house.cycle({"camera": 500}, after=290, watts=1000, one_at_a_time=True)
    assert not house.budget.request_heat_pump("studio", 500, False)
    house.cycle({"camera": 500}, after=15, watts=1000, one_at_a_time=True)  # 305 s, the same value
    assert house.budget.request_heat_pump("studio", 500, False)
