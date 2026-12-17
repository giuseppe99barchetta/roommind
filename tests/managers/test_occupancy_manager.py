"""People at home, only pets, or nobody: the delay, uncertain readings and restarts."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.managers.occupancy_manager import OccupancyManager, pet_targets_of
from custom_components.roommind.utils.presence_utils import is_presence_away

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC).timestamp()
MIN = 60
CAT, DOG = "binary_sensor.cat", "device_tracker.dog"


class House:
    def __init__(self, **settings):
        self.states: dict[str, str] = {"person.a": "home", "person.b": "home"}
        self.reported: dict[str, float] = {}
        self.settings = {
            "presence_enabled": True,
            "presence_persons": ["person.a", "person.b"],
            "pet_comfort_enabled": True,
            **settings,
        }
        self.hass = MagicMock()
        self.hass.is_running = True
        self.hass.states.get = self._state
        self.manager = OccupancyManager(self.hass)

    def _state(self, entity_id):
        value = self.states.get(entity_id)
        if value is None:
            return None
        reported = datetime.fromtimestamp(self.reported.get(entity_id, NOW), tz=UTC)
        return SimpleNamespace(entity_id=entity_id, state=value, attributes={}, last_reported=reported)

    def people(self, state):
        self.states["person.a"] = self.states["person.b"] = state

    def at(self, minute):
        self.manager.update(self.settings, NOW + minute * MIN)
        unsaved = self.manager.unsaved()
        if unsaved is not None:
            self.settings["occupancy_state"] = unsaved
        return self.manager.status.mode

    def restart(self):
        self.manager = OccupancyManager(self.hass)


def test_one_person_at_home_is_home():
    house = House()
    house.states["person.a"] = "not_home"
    assert house.at(0) == "home"
    assert house.at(600) == "home"
    assert not house.manager.is_away({}, house.settings)


def test_pets_only_starts_after_the_delay_and_ends_at_once():
    house = House()
    house.people("not_home")
    assert house.at(0) == "home"
    assert house.manager.status.activation_at == NOW + 30 * MIN
    assert house.at(29) == "home"
    assert not house.manager.is_away({}, house.settings)
    assert house.at(30) == "pets_only"
    assert house.manager.is_away({}, house.settings)
    assert house.manager.status.activation_at is None
    house.states["person.b"] = "home"
    assert house.at(31) == "home"
    assert not house.manager.is_away({}, house.settings)


def test_a_return_during_the_delay_starts_it_again():
    house = House()
    house.people("not_home")
    house.at(0)
    house.states["person.a"] = "home"
    house.at(20)
    house.states["person.a"] = "not_home"
    assert house.at(21) == "home"
    assert house.at(50) == "home"
    assert house.at(51) == "pets_only"


def test_moving_between_zones_does_not_restart_the_delay():
    house = House()
    house.people("not_home")
    house.at(0)
    house.states["person.a"] = "Work"
    assert house.at(30) == "pets_only"


def test_a_restart_during_the_delay_and_during_the_absence():
    house = House()
    house.people("not_home")
    house.at(0)
    house.restart()
    house.people("unknown")
    assert house.at(10) in ("home", "unknown")
    assert not house.manager.is_away({}, house.settings)
    house.people("not_home")
    assert house.at(29) == "home"
    assert house.at(30) == "pets_only"
    house.restart()
    house.people("unavailable")
    assert house.at(31) == "pets_only"
    house.people("not_home")
    assert house.at(32) == "pets_only"


def test_unknown_people_hold_a_certain_absence_for_a_while_only():
    house = House(pet_away_delay_minutes=0)
    house.people("not_home")
    assert house.at(0) == "pets_only"
    house.people("unknown")
    assert house.at(1) == "pets_only"
    assert house.at(29) == "pets_only"
    assert house.at(32) == "unknown"
    assert not house.manager.is_away({}, house.settings)


def test_unknown_people_are_never_an_absence():
    house = House(pet_away_delay_minutes=0)
    house.people("unknown")
    assert house.at(0) == "unknown"
    assert house.at(6000) == "unknown"
    assert not house.manager.status.pet_active


def test_a_group_of_people_counts():
    house = House(presence_persons=["group.people"], pet_away_delay_minutes=0)
    house.states["group.people"] = "home"
    assert house.at(0) == "home"
    house.states["group.people"] = "not_home"
    assert house.at(1) == "pets_only"


def test_any_pet_is_enough_and_the_states_are_configurable():
    entities = [{"entity_id": CAT, "states": ["on"]}, {"entity_id": DOG, "states": ["garden", "home"]}]
    house = House(pet_presence_mode="entities", pet_presence_entities=entities, pet_away_delay_minutes=0)
    house.people("not_home")
    house.states.update({CAT: "off", DOG: "garden"})
    assert house.at(0) == "pets_only"
    house.states[DOG] = "not_home"
    assert house.at(1) == "away"
    house.states[CAT] = "on"
    assert house.at(2) == "pets_only"


@pytest.mark.parametrize("reading", ["unknown", "unavailable", None])
@pytest.mark.parametrize(("fallback", "expected"), [("present", "pets_only"), ("last_known", "away")])
def test_uncertain_pets_follow_the_fallback(reading, fallback, expected):
    house = House(
        pet_presence_mode="entities",
        pet_presence_entities=[{"entity_id": CAT}],
        pet_presence_fallback=fallback,
        pet_away_delay_minutes=0,
    )
    house.people("not_home")
    if reading is not None:
        house.states[CAT] = reading
    # Never read for certain: pets count as at home with either fallback
    assert house.at(0) == "pets_only"
    assert house.manager.status.pets_uncertain
    house.states[CAT] = "off"
    assert house.at(1) == "away"
    if reading is None:
        del house.states[CAT]
    else:
        house.states[CAT] = reading
    assert house.at(2) == expected


def test_entity_mode_without_entities_is_uncertain():
    house = House(pet_presence_mode="entities", pet_away_delay_minutes=0)
    house.people("not_home")
    assert house.at(0) == "pets_only"
    assert house.manager.status.pets_uncertain


def test_an_old_reading_is_uncertain_when_an_age_is_set():
    house = House(pet_presence_mode="entities", pet_presence_entities=[{"entity_id": CAT}], pet_away_delay_minutes=0)
    house.people("not_home")
    house.states[CAT] = "off"
    house.reported[CAT] = NOW - 7 * 3600
    assert house.at(0) == "away"
    house.settings["pet_presence_max_age_hours"] = 6
    assert house.at(1) == "pets_only"


def test_manual_presence_counts_at_once():
    house = House(pet_presence_mode="manual")
    house.people("not_home")
    house.at(0)
    assert house.at(30) == "pets_only"
    house.settings["pet_manual_present"] = False
    assert house.at(31) == "away"
    house.settings["pet_manual_present"] = True
    assert house.at(32) == "pets_only"


@pytest.mark.parametrize(("behavior", "pets"), [("follow", False), ("home", True), ("away", False)])
def test_vacation_has_its_own_pet_rule_and_no_delay(behavior, pets):
    house = House(
        pet_presence_mode="manual",
        pet_manual_present=False,
        pet_vacation_behavior=behavior,
        vacation_temp=15.0,
        vacation_until=NOW + 3600,
    )
    house.people("not_home")
    house.at(0)
    with patch("time.time", return_value=NOW):
        assert (house.manager.pet_plan({}, house.settings) is not None) is pets


def test_people_of_one_room_keep_the_plain_rule_while_the_house_is_not_empty():
    house = House()
    house.states["person.a"] = "not_home"
    house.at(0)
    room = {"presence_persons": ["person.a"]}
    assert house.manager.is_away(room, house.settings)
    assert house.manager.pet_plan(room, house.settings) is None


def test_a_room_with_some_of_the_people_waits_the_delay_when_everybody_left():
    house = House()
    room = {"presence_persons": ["person.a"]}
    house.people("not_home")
    house.at(0)
    assert not house.manager.is_away(room, house.settings)
    house.at(30)
    assert house.manager.is_away(room, house.settings)
    assert house.manager.pet_plan(room, house.settings) is not None


def test_a_tracker_that_flips_does_not_write_the_store_each_time():
    house = House()
    saves = 0
    for minute in range(20):
        house.people("not_home" if minute % 2 else "home")
        before = house.settings.get("occupancy_state")
        house.at(minute)
        saves += house.settings.get("occupancy_state") != before
    assert 1 <= saves <= 5
    # The end of the delay is stored at once
    house.people("not_home")
    house.at(20)
    house.at(60)
    assert house.settings["occupancy_state"]["absent"] is True


def test_switched_off_it_is_the_plain_rule_and_stores_nothing():
    house = House(pet_comfort_enabled=False)
    house.people("not_home")
    house.at(0)
    assert house.manager.is_away({}, house.settings) is True
    assert house.manager.is_away({}, house.settings) == is_presence_away(house.hass, {}, house.settings)
    assert house.manager.pet_plan({}, house.settings) is None
    assert not house.settings.get("occupancy_state")


def test_switching_it_off_forgets_the_absence():
    house = House()
    house.people("not_home")
    house.at(0)
    house.settings["pet_comfort_enabled"] = False
    house.at(60)
    house.settings["pet_comfort_enabled"] = True
    assert house.at(61) == "home"


@pytest.mark.parametrize("stored", [{"absent_since": "x", "absent": True, "pets_last": 3}, "broken", None])
def test_damaged_stored_state_is_ignored(stored):
    house = House(occupancy_state=stored)
    house.people("not_home")
    assert house.at(0) in ("home", "pets_only")


def test_room_values_win_over_the_house_and_rooms_can_stay_out():
    settings = {"pet_comfort_enabled": True, "pet_comfort_heat": 18.5, "pet_comfort_cool": 27.0}
    assert pet_targets_of({}, settings) == TargetTemps(18.5, 27.0)
    assert pet_targets_of({"pet_comfort_heat": 19.0, "pet_comfort_cool": 19.5}, settings) == TargetTemps(19.0, 21.0)
    assert pet_targets_of({"pet_comfort_enabled": False}, settings) is None
    assert pet_targets_of({"is_outdoor": True}, settings) is None


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("2026-12-17T18:00:00+00:00", 6 * 3600),
        ("2026-12-17 18:00:00", 6 * 3600),
        ("2026-12-17T08:00:00+00:00", None),
        ("soon", None),
        ("unavailable", None),
    ],
)
def test_expected_return(state, expected):
    house = House(expected_return_entity="input_datetime.back")
    house.states["input_datetime.back"] = state
    with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", UTC):
        result = house.manager.expected_return(house.settings, NOW)
    assert result == (None if expected is None else NOW + expected)
