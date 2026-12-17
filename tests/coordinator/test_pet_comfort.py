"""Pet Comfort Mode in the control loop: targets, precedences, planner, priority, alerts, entities."""

from __future__ import annotations

import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import (
    DOMAIN,
    TARGET_REASON_AWAY,
    TARGET_REASON_OVERRIDE,
    TARGET_REASON_PETS,
    TARGET_REASON_VACATION,
    TargetTemps,
)
from custom_components.roommind.coordinator import pet_entity_unique_ids
from custom_components.roommind.services.analytics_service import _compute_target_forecast
from custom_components.roommind.utils.schedule_utils import make_target_resolver

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get
from .test_cold_room_alert import CLOCK, DISMISS, SEND
from .test_device_holds import AC, AREA
from .test_device_holds_cycle import Cycle

PETS = {
    "presence_enabled": True,
    "presence_persons": ["person.a"],
    "pet_comfort_enabled": True,
    "pet_away_delay_minutes": 0,
    "pet_comfort_heat": 18.5,
}
OVERRIDE = {"override_heat": 23.0, "override_cool": 25.0, "override_until": None, "override_type": "custom"}
VACATION = {"vacation_temp": 15.0, "vacation_until": time.time() + 86400}
NEVER: dict = {}


def _resolve(hass, entry, room=None, settings=None, *, person="not_home", blocks=None, schedule="on"):
    """Live targets and reason plus the planner's resolver."""
    room = {**SAMPLE_ROOM, **(room or {})}
    settings = {**PETS, **(settings or {})}
    base = make_mock_states_get(schedule_state=schedule)
    trackers = {"person.a": SimpleNamespace(entity_id="person.a", state=person, attributes={})}
    hass.states.get = MagicMock(side_effect=lambda eid: trackers.get(eid) or base(eid))
    hass.data = {DOMAIN: {"store": _make_store_mock({room["area_id"]: room}, settings)}}
    coordinator = _create_coordinator(hass, entry)
    coordinator.occupancy.update(settings)
    entity = "schedule.living_room_heating" if blocks is not None else None
    live, reason = coordinator._resolve_target_temps_and_reason(room, settings, blocks, entity)
    away = not room.get("ignore_presence") and coordinator._is_presence_away(room, settings)
    plan = coordinator.occupancy.pet_plan(room, settings)
    base_resolver = make_target_resolver(blocks, room, settings, presence_away=away, pets=plan)
    ahead = coordinator._lookahead_resolver(base_resolver, room, settings, away, plan)
    return live, reason, ahead


def _check(result, heat, cool, reason):
    live, why, ahead = result
    assert (live, why) == (TargetTemps(heat, cool), reason)
    assert ahead(time.time()) == live  # the planner aims at what the room shows


@pytest.mark.parametrize(
    ("room", "settings", "expected"),
    [
        ({}, {}, (18.5, 27.0, TARGET_REASON_PETS)),
        ({"pet_comfort_heat": 19.0}, {}, (19.0, 27.0, TARGET_REASON_PETS)),
        ({"pet_comfort_cool": 28.0}, {"pet_comfort_cool": 26.0}, (18.5, 28.0, TARGET_REASON_PETS)),
        # The away action "off" does not switch off a room with pets; cooling stays off without a pet target
        ({}, {"presence_away_action": "off"}, (18.5, None, TARGET_REASON_PETS)),
        # Excluded rooms follow the ordinary absence
        ({"pet_comfort_enabled": False}, {}, (17.0, 27.0, TARGET_REASON_AWAY)),
        ({"pet_comfort_enabled": False}, {"presence_away_action": "off"}, (None, None, TARGET_REASON_AWAY)),
        ({}, {"pet_presence_mode": "manual", "pet_manual_present": False}, (17.0, 27.0, TARGET_REASON_AWAY)),
        # Manual requests come first, unless absence clears them
        (OVERRIDE, {}, (23.0, 25.0, TARGET_REASON_OVERRIDE)),
        (OVERRIDE, {"presence_clears_override": True}, (18.5, 27.0, TARGET_REASON_PETS)),
        ({"ignore_presence": True}, {}, (21.0, 24.0, "")),
        # Vacation
        ({}, VACATION, (18.5, 27.0, TARGET_REASON_PETS)),
        ({}, {**VACATION, "pet_vacation_behavior": "away"}, (15.0, 27.0, TARGET_REASON_VACATION)),
        ({"pet_comfort_enabled": False}, VACATION, (15.0, 27.0, TARGET_REASON_VACATION)),
        # Off: nothing changes
        ({}, {"pet_comfort_enabled": False}, (17.0, 27.0, TARGET_REASON_AWAY)),
        ({}, {"pet_comfort_enabled": False, **VACATION}, (15.0, 27.0, TARGET_REASON_VACATION)),
    ],
)
def test_targets_and_precedence(hass, mock_config_entry, room, settings, expected):
    _check(_resolve(hass, mock_config_entry, room, settings), *expected)


def test_people_at_home_and_a_running_delay_keep_the_ordinary_targets(hass, mock_config_entry):
    _check(_resolve(hass, mock_config_entry, person="home"), 21.0, 24.0, "")
    _check(_resolve(hass, mock_config_entry, settings={"pet_away_delay_minutes": 30}), 21.0, 24.0, "")


def test_vacation_protects_the_pets_also_without_presence_detection(hass, mock_config_entry):
    settings = {"presence_enabled": False, **VACATION}
    _check(_resolve(hass, mock_config_entry, settings=settings), 18.5, 27.0, TARGET_REASON_PETS)


@pytest.mark.parametrize(
    ("behavior", "off_action", "expected"),
    [
        ("keep", "off", (18.5, 27.0)),
        ("schedule", "eco", (17.0, 27.0)),
        ("schedule", "off", (None, None)),
    ],
)
def test_outside_the_schedule(hass, mock_config_entry, behavior, off_action, expected):
    settings = {"pet_night_behavior": behavior, "schedule_off_action": off_action}
    result = _resolve(hass, mock_config_entry, settings=settings, blocks=NEVER, schedule="off")
    _check(result, *expected, TARGET_REASON_PETS)


def test_the_schedule_rule_outside_is_never_warmer_than_the_pet_target(hass, mock_config_entry):
    settings = {"pet_night_behavior": "schedule", "pet_comfort_heat": 16.0}
    result = _resolve(hass, mock_config_entry, settings=settings, blocks=NEVER, schedule="off")
    _check(result, 16.0, 27.0, TARGET_REASON_PETS)


def test_inside_a_block_the_schedule_rule_gives_the_pet_target(hass, mock_config_entry):
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    blocks = {day: [{"from": "00:00:00", "to": "23:59:59", "data": {"heat_temperature": 22}}] for day in days}
    result = _resolve(hass, mock_config_entry, settings={"pet_night_behavior": "schedule"}, blocks=blocks)
    _check(result, 18.5, 27.0, TARGET_REASON_PETS)


def test_the_planner_adds_no_night_setback_but_uses_the_pet_night_target(hass, mock_config_entry):
    night = {"night_mode_enabled": True, "night_start": "22:00", "night_end": "07:00", "night_ramp_minutes": 0}
    zone = datetime.now().astimezone().tzinfo
    at_night = datetime(2026, 12, 15, 2, 30, tzinfo=zone).timestamp()
    by_day = datetime(2026, 12, 15, 12, 30, tzinfo=zone).timestamp()
    with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", zone):
        ahead = _resolve(hass, mock_config_entry, night)[2]
        assert ahead(at_night).heat == ahead(by_day).heat == 18.5
        settings = {"pet_night_behavior": "night_target", "pet_night_heat": 17.5}
        ahead = _resolve(hass, mock_config_entry, {**night, "night_mode_enabled": False}, settings)[2]
        assert (ahead(at_night).heat, ahead(by_day).heat) == (17.5, 18.5)


def _home(hass, entry, *, room=None, temp=17.0, **settings):
    home = Cycle(hass, entry, **{**PETS, **settings})
    home.room.update(room or {})
    home.states["person.a"] = SimpleNamespace(entity_id="person.a", state="not_home", attributes={})
    home.weather(room=temp, outdoor=5.0)
    return home


@pytest.mark.asyncio
async def test_a_cycle_heats_to_the_pet_target_only(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    state = await home.cycle()
    assert (state["target_reason"], state["heat_target"], state["presence_away"]) == (TARGET_REASON_PETS, 18.5, True)
    assert state["mode"] == "heating"


@pytest.mark.asyncio
async def test_a_room_above_the_pet_target_rests(hass, mock_config_entry):
    state = await _home(hass, mock_config_entry, temp=19.5).cycle()
    assert state["mode"] == "idle"


@pytest.mark.asyncio
async def test_summer_cools_to_the_pet_cooling_target(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, pet_comfort_cool=27.0)
    home.weather(room=30.0, outdoor=33.0)
    state = await home.cycle()
    assert (state["mode"], state["cool_target"]) == ("cooling", 27.0)


@pytest.mark.asyncio
async def test_an_open_window_still_wins(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room={"window_sensors": ["binary_sensor.window"]})
    home.states["binary_sensor.window"] = SimpleNamespace(
        entity_id="binary_sensor.window", state="on", attributes={}, last_changed=None
    )
    state = await home.cycle()
    assert (state["window_open"], state["mode"]) == (True, "idle")


@pytest.mark.asyncio
async def test_live_night_mode_lowers_people_not_pets(hass, mock_config_entry):
    night = {"night_mode_enabled": True, "night_start": "00:00", "night_end": "23:59", "night_ramp_minutes": 0}
    home = _home(hass, mock_config_entry, room=night)
    state = await home.cycle()
    assert state["heat_target"] == 18.5
    home.states["person.a"].state = "home"
    state = await home.cycle()
    assert state["heat_target"] < 21.0


@pytest.mark.asyncio
async def test_the_occupancy_is_stored_for_a_restart(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    await home.cycle()
    saved = [c.args[0] for c in home.store.async_save_settings.call_args_list if "occupancy_state" in c.args[0]]
    assert len(saved) == 1
    assert saved[0]["occupancy_state"]


@pytest.mark.asyncio
async def test_a_priority_room_moves_up_only_while_pets_are_alone(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room={"pet_priority": True})
    state = await home.cycle()
    home.coordinator.rooms = {AREA: state}
    tier = home.coordinator._capacity_tier(AREA, home.room)
    assert (tier["base"], tier["reason"]) == (2, "pets")
    home.states["person.a"].state = "home"
    state = await home.cycle()
    home.coordinator.rooms = {AREA: state}
    assert home.coordinator._capacity_tier(AREA, home.room)["reason"] != "pets"


def test_the_planner_prepares_the_house_for_a_known_return(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    back = float(int(time.time()) + 3600)
    states = {
        "person.a": SimpleNamespace(entity_id="person.a", state="not_home", attributes={}),
        "sensor.back": SimpleNamespace(
            entity_id="sensor.back", state=datetime.fromtimestamp(back).astimezone().isoformat(), attributes={}
        ),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    settings = {**PETS, "expected_return_entity": "sensor.back"}
    coordinator.occupancy.update(settings)
    plan = coordinator.occupancy.pet_plan(SAMPLE_ROOM, settings)

    def build(away, pets=plan):
        return make_target_resolver(None, SAMPLE_ROOM, settings, presence_away=away, pets=pets if away else None)

    ahead = coordinator.occupancy.with_expected_return(settings, True, build)
    assert (ahead(back - 60).heat, ahead(back + 60).heat) == (18.5, 21.0)


@pytest.mark.asyncio
async def test_the_analytics_forecast_shows_the_pet_target(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    tracker = SimpleNamespace(entity_id="person.a", state="not_home", attributes={})
    hass.states.get = MagicMock(side_effect=lambda eid: tracker if eid == "person.a" else None)
    coordinator.occupancy.update(PETS)
    room = {**SAMPLE_ROOM, "schedules": []}
    points = await _compute_target_forecast(hass, room, PETS, occupancy=coordinator.occupancy)
    assert {p["heat_target"] for p in points} == {18.5}


async def _alerts(home, *minutes):
    with patch(SEND, AsyncMock()) as send, patch(DISMISS) as dismiss:
        for minute in minutes:
            with patch(CLOCK, return_value=minute * 60.0):
                await home.cycle()
        return (
            [call.kwargs["tag_suffix"] for call in send.call_args_list],
            [call.args[2] for call in dismiss.call_args_list],
        )


ALERTS = {"pet_notifications_enabled": True, "pet_alert_minutes": 60}
PRIORITY = {"pet_priority": True, "cold_alert_temperature": 0}


@pytest.mark.asyncio
async def test_a_cold_priority_room_is_reported_once_and_taken_back(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room=PRIORITY, temp=16.0, **ALERTS)
    assert (await _alerts(home, 0, 59))[0] == []
    assert (await _alerts(home, 60, 61, 120))[0] == ["pet_cold"]
    home.weather(room=17.5, outdoor=5.0)
    assert "pet_cold" in (await _alerts(home, 122))[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("settings", "temp", "kind"),
    [
        ({"pet_max_temperature": 26.0}, 28.0, "pet_hot"),
        ({"pet_presence_mode": "entities"}, 18.5, "pet_presence"),
    ],
)
async def test_the_other_alerts(hass, mock_config_entry, settings, temp, kind):
    home = _home(hass, mock_config_entry, room=PRIORITY, temp=temp, **ALERTS, **settings)
    assert kind in (await _alerts(home, 0, 61, 241))[0]


@pytest.mark.asyncio
async def test_a_missing_reading_and_dead_devices_are_reported(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room=PRIORITY, **ALERTS)
    home.states["sensor.living_room_temp"] = None
    for eid in (AC, "climate.living_trv"):
        if home.states.get(eid) is not None:
            home.states[eid].state = "unavailable"
    assert "pet_no_source" in (await _alerts(home, 0, 61))[0]


@pytest.mark.asyncio
async def test_a_room_that_gets_cold_again_alerts_again(hass, mock_config_entry):
    home = _home(hass, mock_config_entry, room=PRIORITY, temp=16.0, **ALERTS)
    assert (await _alerts(home, 0, 60))[0] == ["pet_cold"]
    home.weather(room=18.5, outdoor=5.0)
    await _alerts(home, 70)
    home.weather(room=16.0, outdoor=5.0)
    assert (await _alerts(home, 80, 141))[0] == ["pet_cold"]


@pytest.mark.asyncio
async def test_alerts_reach_targets_that_only_want_them_at_home(hass, mock_config_entry):
    target = {"entity_id": "notify.phone", "person_entity": "person.a", "notify_when": "home_only"}
    home = _home(hass, mock_config_entry, room=PRIORITY, temp=16.0, **ALERTS, mold_notification_targets=[target])
    with patch(SEND, AsyncMock()) as send:
        for minute in (0, 60):
            with patch(CLOCK, return_value=minute * 60.0):
                await home.cycle()
    assert send.call_args.args[2] == [{**target, "notify_when": "always"}]


@pytest.mark.asyncio
async def test_a_failed_save_of_the_occupancy_does_not_stop_the_cycle(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    home.store.async_save_settings = AsyncMock(side_effect=OSError("disk full"))
    assert (await home.cycle())["target_reason"] == TARGET_REASON_PETS


@pytest.mark.asyncio
async def test_no_alerts_unless_asked_for(hass, mock_config_entry):
    assert (await _alerts(_home(hass, mock_config_entry, room=PRIORITY, temp=14.0), 0, 61))[0] == []
    other = {**PRIORITY, "pet_priority": False}
    assert (await _alerts(_home(hass, mock_config_entry, room=other, temp=14.0, **ALERTS), 0, 61))[0] == []
    at_home = _home(hass, mock_config_entry, room=PRIORITY, temp=14.0, **ALERTS)
    at_home.states["person.a"].state = "home"
    assert (await _alerts(at_home, 0, 61))[0] == []


@pytest.mark.parametrize("language", ["it", "en"])
@pytest.mark.parametrize(
    "kind", ["pet_presence", "pet_cold", "pet_stuck", "pet_hot", "pet_no_reading", "pet_no_source"]
)
def test_alert_texts(hass, mock_config_entry, language, kind):
    hass.config.language = language
    coordinator = _create_coordinator(hass, mock_config_entry)
    values = {"temp": 16.0, "target": 19.0, "limit": None, "minutes": 60.0}
    title, message = coordinator._pet_alert_text("sala", kind, values)
    assert title and message


def test_entities_exist_only_when_asked_for(hass, mock_config_entry):
    assert pet_entity_unique_ids({}) == frozenset()
    store = _make_store_mock({}, {"pet_comfort_enabled": True})
    hass.data = {DOMAIN: {"store": store}}
    coordinator = _create_coordinator(hass, mock_config_entry)
    added: list = []
    coordinator.async_add_entities = coordinator.async_add_binary_sensor_entities = added.extend
    coordinator.async_add_switch_entities = added.extend
    coordinator.async_sync_pet_entities()
    coordinator.async_sync_pet_entities()  # nothing twice
    assert sorted(entity.entity_id for entity in added) == [
        "binary_sensor.roommind_pet_comfort_active",
        "binary_sensor.roommind_pets_present",
        "sensor.roommind_occupancy_mode",
    ]

    store.get_settings.return_value = {"pet_comfort_enabled": True, "pet_presence_mode": "manual"}
    coordinator.async_sync_pet_entities()
    assert added[-1].entity_id == "switch.roommind_pets_home"

    registry = MagicMock()
    registry.entities = {
        e.entity_id: SimpleNamespace(platform=DOMAIN, unique_id=e.unique_id, entity_id=e.entity_id) for e in added
    }
    store.get_settings.return_value = {}
    with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
        coordinator.async_sync_pet_entities()
    assert {call.args[0] for call in registry.async_remove.call_args_list} == {e.entity_id for e in added}


@pytest.mark.asyncio
async def test_the_manual_switch_and_the_delay_attributes(hass, mock_config_entry):
    from custom_components.roommind.sensor import RoomMindOccupancyModeSensor, RoomMindTargetTemperatureSensor
    from custom_components.roommind.switch import RoomMindPetsHomeSwitch

    home = _home(hass, mock_config_entry, pet_away_delay_minutes=30, pet_presence_mode="manual")
    home.store.get_room = home.store.get_rooms.return_value.get
    state = await home.cycle()
    home.coordinator.data = {"rooms": {AREA: state}}
    switch = RoomMindPetsHomeSwitch(home.coordinator)
    switch.async_write_ha_state = MagicMock()
    home.coordinator.async_request_refresh = AsyncMock()
    assert switch.is_on
    await switch.async_turn_off()
    home.store.async_save_settings.assert_awaited_with({"pet_manual_present": False})
    await switch.async_turn_on()
    home.store.async_save_settings.assert_awaited_with({"pet_manual_present": True})

    sensor = RoomMindOccupancyModeSensor(home.coordinator)
    assert sensor.native_value == "home"
    attributes = sensor.extra_state_attributes
    assert attributes["next_mode"] == "pets_only"
    assert 1700 < attributes["activation_delay_remaining"] <= 1800

    target = RoomMindTargetTemperatureSensor(home.coordinator, AREA)
    assert target.extra_state_attributes["pet_heat_target"] == 18.5
