"""Vacation temperatures per room, cooling off, and the heating raise against mold (1.39.0)."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.const import DOMAIN, TargetTemps
from custom_components.roommind.coordinator import RoomMindCoordinator
from custom_components.roommind.services.analytics_service import _compute_target_forecast
from custom_components.roommind.utils.schedule_utils import make_target_resolver, vacation_targets

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get
from .test_device_holds import AC, AREA
from .test_device_holds_cycle import Cycle

VACATION = {"vacation_temp": 16.0, "vacation_until": 4e9}
HOUR = 3600


# --- the rule ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("room", "settings", "expected"),
    [
        ({}, {}, (16.0, 27.0)),  # as in 1.37.7
        ({"vacation_heat": None, "vacation_cool": None}, {"vacation_cool": None}, (16.0, 27.0)),
        ({"vacation_heat": 17.0}, {}, (17.0, 27.0)),
        ({"vacation_cool": 29.0}, {}, (16.0, 29.0)),
        ({}, {"vacation_cool": 30.0}, (16.0, 30.0)),
        ({"vacation_cool": 28.0}, {"vacation_cool": 30.0}, (16.0, 28.0)),
        ({"vacation_heat": 28.0}, {"vacation_cool": 26.0}, (28.0, 28.0)),  # never below the heating
        ({"vacation_cool": 28.0}, {"vacation_cooling_enabled": False}, (16.0, None)),
    ],
)
def test_live_planner_and_analytics_agree(hass, mock_config_entry, room, settings, expected):
    room = {**SAMPLE_ROOM, **room}
    settings = {**VACATION, **settings}
    hass.data = {DOMAIN: {"store": _make_store_mock({room["area_id"]: room}, settings)}}
    hass.states.get = MagicMock(side_effect=make_mock_states_get())
    coordinator = _create_coordinator(hass, mock_config_entry)

    assert coordinator._resolve_target_temps_and_reason(room, settings) == (TargetTemps(*expected), "vacation")
    assert make_target_resolver(None, room, settings)(time.time()) == TargetTemps(*expected)


def test_an_override_paused_by_the_absence_leaves_the_room_on_vacation(hass, mock_config_entry):
    room = {**SAMPLE_ROOM, "vacation_heat": 17.0}
    room.update(override_heat=23.0, override_cool=25.0, override_until=None)
    settings = {**VACATION, "presence_enabled": True, "presence_persons": ["person.a"]}
    hass.data = {DOMAIN: {"store": _make_store_mock({room["area_id"]: room}, settings)}}
    hass.states.get = MagicMock(return_value=SimpleNamespace(entity_id="person.a", state="not_home", attributes={}))
    coordinator = _create_coordinator(hass, mock_config_entry)
    assert coordinator._resolve_target_temps_and_reason(room, settings) == (TargetTemps(23.0, 25.0), "override")
    settings["presence_clears_override"] = True
    assert coordinator._resolve_target_temps_and_reason(room, settings) == (TargetTemps(17.0, 27.0), "vacation")
    assert make_target_resolver(None, room, settings, presence_away=True)(time.time()) == TargetTemps(17.0, 27.0)


def test_without_a_vacation_temperature_there_is_no_vacation():
    assert vacation_targets({"vacation_heat": 17.0}, {"vacation_until": 4e9}) is None


def test_the_planner_goes_back_to_normal_when_the_vacation_ends():
    now = time.time()
    settings = {"vacation_temp": 16.0, "vacation_until": now + HOUR, "vacation_cooling_enabled": False}
    resolver = make_target_resolver(None, {**SAMPLE_ROOM, "vacation_heat": 17.0}, settings, vacation_boost=2.0)
    assert resolver(now) == TargetTemps(19.0, None)
    assert resolver(now + 2 * HOUR) == TargetTemps(21.0, 24.0)


def test_the_raise_lifts_cooling_only_to_stay_above_the_heating():
    room = {"vacation_heat": 26.0, "vacation_cool": 27.0}
    assert vacation_targets(room, VACATION, 1.0) == TargetTemps(27.0, 27.0)
    assert vacation_targets(room, VACATION, 3.0) == TargetTemps(29.0, 29.0)
    assert vacation_targets({"vacation_heat": 34.0}, VACATION, 3.0) == TargetTemps(35.0, 35.0)


# --- cooling off ---------------------------------------------------------------


def _split(*modes, state="off"):
    return SimpleNamespace(
        state=state,
        attributes={
            "hvac_modes": ["off", *modes],
            "min_temp": 16,
            "max_temp": 31,
            "target_temp_step": 1,
            "current_temperature": 33.0,
            "temperature": 16,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("climate_mode", ["auto", "cool_only"])
@pytest.mark.parametrize("sensor", [True, False])
@pytest.mark.parametrize("modes", [("cool",), ("heat", "cool"), ("heat", "cool", "heat_cool")])
@pytest.mark.parametrize("running", ["off", "cool"])
@pytest.mark.parametrize("outdoor", [20.0, 34.0])  # at 20 the season allows both directions
async def test_a_hot_room_is_not_cooled(hass, mock_config_entry, climate_mode, sensor, modes, running, outdoor):
    async def run(**settings):
        home = Cycle(hass, mock_config_entry, trv=False, boiler=False, orchestrated=False, **VACATION, **settings)
        home.room["climate_mode"] = climate_mode
        if not sensor:
            home.room["temperature_sensor"] = ""
        home.states[AC] = _split(*modes, state=running)
        home.weather(room=33.0, outdoor=outdoor)
        return home, await home.cycle()

    home, state = await run()
    assert home.started(AC) or running == "cool"  # it would be cooled
    home, state = await run(vacation_cooling_enabled=False)
    cooling = [data for _service, data in home.started(AC) if data["hvac_mode"] != "heat"]
    assert cooling == []
    assert state["commanded_mode"] != "cooling"
    assert (state["heat_target"], state["cool_target"]) == (16.0, None)
    assert state["force_off"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sensor", [True, False])
async def test_a_cold_room_is_still_heated_with_cooling_off(hass, mock_config_entry, sensor):
    home = Cycle(
        hass,
        mock_config_entry,
        trv=False,
        boiler=False,
        orchestrated=False,
        **VACATION,
        vacation_cooling_enabled=False,
    )
    if not sensor:
        home.room["temperature_sensor"] = ""
    home.states[AC] = _split("heat", "cool", "heat_cool")
    home.states[AC].attributes["current_temperature"] = 12.0
    home.weather(room=12.0, outdoor=2.0)
    state = await home.cycle()
    assert state["mode"] == "heating"
    assert {data["hvac_mode"] for _service, data in home.started(AC)} == {"heat"}


@pytest.mark.asyncio
async def test_mold_prevention_still_dries_with_cooling_off(hass, mock_config_entry):
    home = Cycle(
        hass,
        mock_config_entry,
        trv=False,
        boiler=False,
        orchestrated=False,
        **VACATION,
        vacation_cooling_enabled=False,
        mold_prevention_enabled=True,
    )
    home.states[AC] = _split("heat", "cool", "dry")
    home.weather(room=26.0, outdoor=20.0)
    home.coordinator._evaluate_mold_risk = AsyncMock(return_value=("critical", 90.0, True, "dry", None, True, None))
    await home.cycle()
    assert "dry" in {data["hvac_mode"] for _service, data in home.started(AC)}


# --- against mold --------------------------------------------------------------


class Clock:
    def __init__(self, monkeypatch):
        self.now = 1_800_000_000.0
        monkeypatch.setattr("custom_components.roommind.coordinator.time.time", lambda: self.now)


class MoldHome(Cycle):
    """A room on vacation whose wall estimate the test sets."""

    def __init__(self, hass, entry, clock, **settings):
        super().__init__(hass, entry, trv=False, boiler=False, **{**VACATION, "vacation_mold_boost": 2.0, **settings})
        self.settings = self.store.get_settings()
        self.clock = clock
        self.reliable = True

    async def at(self, wall, minutes=0.0):
        """The heating target *minutes* later with the wall at *wall*."""
        self.clock.now += minutes * 60
        self.coordinator._evaluate_mold_risk = AsyncMock(
            return_value=("ok", wall, False, None, None, self.reliable, None)
        )
        self.state = await self.cycle()
        return self.state["heat_target"]


@pytest.fixture
def mold(hass, mock_config_entry, monkeypatch):
    return lambda **settings: MoldHome(hass, mock_config_entry, Clock(monkeypatch), **settings)


@pytest.mark.asyncio
async def test_the_raise_needs_an_hour_at_the_threshold(mold):
    home = mold()
    assert [await home.at(74.9, 30) for _ in range(5)] == [16.0] * 5
    assert await home.at(75.0) == 16.0
    assert await home.at(75.0, 59) == 16.0
    assert await home.at(75.0, 1) == 18.0
    assert home.state["vacation_mold_boost"] == 2.0
    assert home.state["target_reason"] == "vacation"


@pytest.mark.asyncio
async def test_a_dip_starts_the_hour_again(mold):
    home = mold()
    await home.at(80.0)
    await home.at(74.0, 50)
    assert await home.at(80.0, 1) == 16.0
    assert await home.at(80.0, 59) == 16.0
    assert await home.at(80.0, 1) == 18.0


@pytest.mark.asyncio
async def test_the_raise_ends_an_hour_below_the_lower_threshold_and_does_not_swing(mold):
    home = mold()
    await home.at(80.0)
    assert await home.at(80.0, 60) == 18.0
    # 75 - 3 * 2 - 1 = 68: between the two the raise stays, however long
    assert [await home.at(68.0, 60) for _ in range(5)] == [18.0] * 5
    assert await home.at(67.9, 1) == 18.0
    assert await home.at(67.9, 59) == 18.0
    assert await home.at(67.9, 1) == 16.0
    assert [await home.at(74.9, 60) for _ in range(5)] == [16.0] * 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        lambda h: h.settings.update(vacation_until=h.clock.now - 1),
        lambda h: h.settings.update(vacation_mold_boost=0),
        lambda h: h.room.update(override_heat=16.0, override_cool=30.0, override_until=None, override_type="custom"),
        lambda h: h.room.update(room_hvac_mode="heat", logical_heat_target=16.0),
        lambda h: h.room.update(climate_mode="cool_only"),
        lambda h: setattr(h, "reliable", False),
        lambda h: h.settings.update(pet_comfort_enabled=True, pet_vacation_behavior="home", pet_comfort_heat=16.0),
    ],
    ids=["end", "off", "override", "manual", "cool_only", "guessed", "pets"],
)
async def test_the_raise_ends_with_the_next_cycle(mold, change):
    home = mold()
    await home.at(80.0)
    assert await home.at(80.0, 60) == 18.0
    change(home)
    await home.at(80.0, 1)
    assert home.state["vacation_mold_boost"] == 0
    assert home.state["heat_target"] != 18.0


@pytest.mark.asyncio
async def test_no_raise_without_a_wall_estimate_or_when_off(mold):
    home = mold()
    assert [await home.at(None, 60) for _ in range(3)] == [16.0] * 3
    home.settings["vacation_mold_boost"] = 0
    assert [await home.at(95.0, 60) for _ in range(3)] == [16.0] * 3


@pytest.mark.asyncio
async def test_a_room_value_is_raised_and_the_night_setback_still_applies(mold):
    home = mold()
    home.room.update(vacation_heat=17.0, night_mode_enabled=True, night_ramp_minutes=0, night_heat_delta=-1.0)
    home.room.update(night_start="00:00", night_end="23:59")
    await home.at(80.0)
    assert await home.at(80.0, 60) == 18.0


@pytest.mark.asyncio
async def test_the_planner_and_the_chart_follow_the_raised_target(hass, mold, monkeypatch):
    seen = []
    original = RoomMindCoordinator._lookahead_resolver

    def spy(*args):
        seen.append(original(*args))
        return seen[-1]

    monkeypatch.setattr(RoomMindCoordinator, "_lookahead_resolver", staticmethod(spy))
    home = mold()
    await home.at(80.0)
    assert await home.at(80.0, 60) == 18.0
    assert seen[-1](home.clock.now).heat == 18.0
    boost = home.coordinator.vacation_mold_boost(AREA, home.settings)
    chart = await _compute_target_forecast(hass, home.room, home.settings, vacation_boost=boost)
    assert {point["heat_target"] for point in chart} == {18.0}


@pytest.mark.asyncio
async def test_a_restart_begins_the_hour_again(hass, mock_config_entry, mold):
    home = mold()
    await home.at(80.0)
    assert await home.at(80.0, 60) == 18.0
    home.coordinator = _create_coordinator(hass, mock_config_entry)
    assert await home.at(80.0) == 16.0  # the vacation itself goes on
    assert await home.at(80.0, 60) == 18.0


@pytest.mark.asyncio
async def test_a_room_turned_outdoor_forgets_its_hour(mold):
    home = mold()
    await home.at(80.0)
    assert AREA in home.coordinator._vacation_mold
    home.room["is_outdoor"] = True
    await home.cycle()
    assert home.coordinator._vacation_mold == {}


class RealMoldHome(MoldHome):
    """The same room with the real mold manager: 16 °C, 65% inside, -5 °C outside give a wall at 85%."""

    def __init__(self, hass, entry, clock):
        super().__init__(hass, entry, clock, mold_detection_enabled=True, mold_notifications_enabled=False)
        self.room["humidity_sensor"] = "sensor.humidity"
        self.weather(room=16.0, outdoor=-5.0)
        self.states["sensor.humidity"] = SimpleNamespace(state="65", attributes={"unit_of_measurement": "%"})

    def outdoor(self, value):
        self.states["sensor.outdoor_temp"].state = str(value)

    async def after(self, minutes):
        self.clock.now += minutes * 60
        return (await self.cycle())["heat_target"]


@pytest.fixture
def real_mold(hass, mock_config_entry, monkeypatch):
    clock = Clock(monkeypatch)
    monkeypatch.setattr("custom_components.roommind.managers.mold_manager.time.time", lambda: clock.now)
    return RealMoldHome(hass, mock_config_entry, clock)


@pytest.mark.asyncio
async def test_an_outdoor_reading_lost_during_the_hour_stops_the_count(real_mold):
    home = real_mold
    assert await home.after(0) == 16.0
    home.outdoor("unavailable")
    assert [await home.after(m) for m in (1, 60, 60)] == [16.0] * 3
    home.outdoor(-5.0)
    assert [await home.after(m) for m in (1, 59)] == [16.0] * 2  # a new hour
    assert await home.after(1) == 18.0


@pytest.mark.asyncio
async def test_an_outdoor_reading_lost_after_the_raise_ends_it(real_mold):
    home = real_mold
    await home.after(0)
    assert await home.after(60) == 18.0
    home.outdoor("unavailable")
    assert [await home.after(m) for m in (1, 60)] == [16.0] * 2
    home.outdoor(-5.0)
    assert [await home.after(m) for m in (1, 59, 1)] == [16.0, 16.0, 18.0]


@pytest.mark.asyncio
async def test_the_weather_stands_in_for_the_outdoor_sensor(real_mold):
    home = real_mold
    home.settings["weather_entity"] = "weather.home"
    home.states["weather.home"] = SimpleNamespace(
        state="cloudy", attributes={"temperature": -5.0, "temperature_unit": "°C"}
    )
    await home.after(0)
    home.outdoor("unavailable")
    assert await home.after(60) == 18.0
    assert home.coordinator.outdoor_temp_effective == -5.0
