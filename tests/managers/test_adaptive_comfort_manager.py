"""When the adaptive offset applies, now and in the look-ahead."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.control.mpc_controller import _with_deadband
from custom_components.roommind.managers.adaptive_comfort_manager import AdaptiveComfortManager, is_enabled
from custom_components.roommind.managers.weather_manager import WeatherManager

NOON = datetime(2026, 12, 17, 11, 0, tzinfo=UTC).timestamp()
HOUR = 3600
ROOM = {"comfort_heat": 20.0, "eco_heat": 17.0, "devices": []}
SETTINGS = {"adaptive_comfort_enabled": True, "weather_entity": "weather.home"}
BASE = TargetTemps(heat=20.0, cool=26.0)
UTCNOW = "custom_components.roommind.managers.weather_manager.dt_util.utcnow"


class Sky:
    """A manager under a sky that can be changed."""

    def __init__(self, *, cloud=100, forecast=None, outdoor=9.0, start=NOON, fahrenheit=False):
        self.states = {}
        self.hass = MagicMock()
        self.hass.config.latitude, self.hass.config.longitude = 44.5, 11.3
        self.hass.config.units.temperature_unit = (
            UnitOfTemperature.FAHRENHEIT if fahrenheit else UnitOfTemperature.CELSIUS
        )
        self.hass.states.get = self.states.get
        self.weather = WeatherManager(self.hass)
        self.manager = AdaptiveComfortManager(self.hass, self.weather)
        self.now = start
        self.outdoor = outdoor
        self.clouds(cloud)
        if forecast is not None:
            self.forecast(forecast)

    def clouds(self, cloud, condition="cloudy"):
        attributes = {} if cloud is None else {"cloud_coverage": cloud}
        self.states["weather.home"] = SimpleNamespace(state=condition, attributes=attributes)

    def forecast(self, clouds):
        self.weather._outdoor_forecast = [
            {
                "datetime": datetime.fromtimestamp(self.now - self.now % HOUR + i * HOUR, tz=UTC).isoformat(),
                "temperature": 8.0,
                "cloud_coverage": cloud,
            }
            for i, cloud in enumerate(clouds)
        ]

    def cycle(
        self, room=None, settings=None, *, blocks=None, reason="", away=False, window=False, mold=False, shading=1.0
    ):
        settings = {**SETTINGS, **(settings or {})}
        self.manager.begin_cycle(settings, self.outdoor, self.now)
        return self.manager.room(
            "r",
            {**ROOM, **(room or {})},
            settings,
            shading=shading,
            outdoor=self.outdoor,
            target_reason=reason,
            presence_away=away,
            window_paused=window,
            mold_prevention=mold,
            in_comfort_block=blocks,
        )

    def settle(self, minutes=180, **kwargs):
        """Cycles up to now, so the smoothing has caught up."""
        end = self.now
        self.now -= minutes * 60
        while self.now < end:
            self.cycle(**kwargs)
            self.now += 60
        self.now = end
        return self.cycle(**kwargs)


def test_off_by_default_and_per_room():
    assert not is_enabled({}, {})
    assert is_enabled({}, {"adaptive_comfort_enabled": True})
    assert is_enabled({"adaptive_comfort_mode": "on"}, {})
    assert not is_enabled({"adaptive_comfort_mode": "off"}, {"adaptive_comfort_enabled": True})
    assert not is_enabled({"adaptive_comfort_mode": "on", "is_outdoor": True}, {})
    assert Sky().cycle(settings={"adaptive_comfort_enabled": False}) is None


def test_the_real_case_a_covered_day_and_a_clear_one():
    covered = Sky(cloud=100, outdoor=9.5).settle()
    clear = Sky(cloud=12, outdoor=7.1).settle()
    assert 0.2 <= covered.apply(BASE, NOON).heat - 20 <= 0.5
    assert covered.apply(BASE, NOON).cool == 26.0
    assert clear.apply(BASE, NOON) == BASE


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"reason": "away", "away": True}, "away"),
        ({"reason": "pets_only"}, "pets_only"),
        ({"window": True}, "window_open"),
        ({"mold": True}, "mold_prevention"),
        ({"settings": {"climate_control_active": False}}, "control_off"),
        ({"settings": {"outdoor_heating_max": 5}}, "mild_weather"),
        ({"settings": {"vacation_until": NOON + HOUR, "vacation_temp": 15}}, "vacation"),
        ({"room": {"climate_control_enabled": False}}, "control_off"),
        ({"room": {"climate_mode": "cool_only"}}, "cool_only"),
        *(({"room": {"room_hvac_mode": mode}}, "manual_mode") for mode in ("heat", "cool", "off", "dry", "fan_only")),
        ({"room": {"override_heat": 22.0, "override_until": None}}, "override"),
        ({"room": {"active_profile": "away"}}, "not_comfort"),
        ({"blocks": lambda _ts: False}, "not_comfort"),
        (
            {
                "room": {
                    "night_mode_enabled": True,
                    "night_start": "10:00",
                    "night_end": "13:00",
                    "night_ramp_minutes": 0,
                }
            },
            "night",
        ),
    ],
)
def test_only_automatic_comfort_is_raised(kwargs, why):
    room = Sky().settle(**kwargs)
    for ts in (NOON, NOON + 600):
        assert room.apply(BASE, ts) == BASE
    estimate = room.describe(BASE, BASE, 20.0)
    assert estimate["suppressed_by"] == why
    assert (estimate["active"], estimate["offset"]) == (False, 0)
    assert estimate["available_offset"] > 0  # ready as soon as the comfort period starts


def test_nothing_to_raise_when_heating_is_off():
    off = TargetTemps(heat=None, cool=None)
    room = Sky().settle()
    assert room.apply(off, NOON) == off
    assert room.describe(off, off, 20.0)["suppressed_by"] == "off"


def test_a_setback_block_is_not_comfort():
    """Schedules with an 18 °C "soft" block beside the 20 °C comfort one."""
    room = Sky().settle(blocks=lambda _ts: True)
    assert room.apply(TargetTemps(heat=18.0, cool=None), NOON).heat == 18.0
    assert room.apply(TargetTemps(heat=19.5, cool=None), NOON).heat > 19.5


def test_the_night_ramp_takes_the_offset_out_gradually():
    night = {"night_mode_enabled": True, "night_start": "10:30", "night_end": "20:00", "night_ramp_minutes": 60}
    plain = Sky().settle().apply(BASE, NOON).heat - 20
    assert Sky().settle(room=night).apply(BASE, NOON).heat - 20 == pytest.approx(plain / 2, abs=0.01)


def test_the_look_ahead_starts_at_the_live_target_and_follows_rules_in_time():
    until = NOON + 30 * 60
    room = Sky(forecast=[100] * 24).settle(room={"override_heat": 22.0, "override_until": until})
    base = lambda ts: TargetTemps(heat=22.0, cool=None) if ts < until else BASE  # noqa: E731
    ahead = room.wrap(base)
    assert ahead(NOON) == room.apply(base(NOON), NOON) == base(NOON)
    assert ahead(until + 60).heat > 20.0


def test_the_planner_does_not_expect_todays_offset_tonight():
    room = Sky(forecast=[100] * 24).settle()
    assert room.apply(BASE, NOON).heat > 20
    assert room.apply(BASE, NOON + 6 * HOUR) == BASE  # after sunset


def test_forecast_clouds_raise_and_a_clearing_sky_lowers_the_planned_target():
    start = NOON - 2 * HOUR
    coming = Sky(cloud=0, forecast=[0, 100, 100, 100, 100], start=start).settle()
    assert coming.apply(BASE, start) == BASE
    assert coming.apply(BASE, start + 3 * HOUR).heat > 20
    clearing = Sky(cloud=100, forecast=[100, 0, 0, 0, 0], start=NOON).settle()
    assert clearing.apply(BASE, NOON + 3 * HOUR).heat < clearing.apply(BASE, NOON).heat


def test_planning_without_the_forecast_lets_the_present_sky_fade():
    start = NOON - 2 * HOUR
    kwargs = {"cloud": 0, "forecast": [0, 100, 100, 100, 100], "start": start}
    room = Sky(**kwargs).settle(settings={"adaptive_comfort_forecast_enabled": False})
    assert room.apply(BASE, start + 3 * HOUR) == BASE
    overcast = Sky(cloud=100, start=start).settle()  # no forecast at all
    assert overcast.apply(BASE, start + 4 * HOUR).heat <= overcast.apply(BASE, start).heat


def test_a_far_forecast_never_outweighs_a_near_one():
    near = Sky(cloud=0, forecast=[0, 100, 100, 100], start=NOON - 2 * HOUR).settle()
    far = Sky(cloud=0, forecast=[0] * 6 + [100] * 30, start=NOON - 8 * HOUR).settle()
    assert far.apply(BASE, NOON + HOUR).heat < near.apply(BASE, NOON + HOUR).heat


def test_a_single_point_block_moves_the_whole_band():
    """The planner splits a narrow pair around its middle: raising one side would halve the offset."""
    room = Sky().settle()
    point = TargetTemps(heat=20.0, cool=20.0)
    raised = room.apply(point, NOON)
    offset = raised.heat - 20.0
    assert offset > 0 and raised.cool == raised.heat
    assert _with_deadband(*raised)[0] - _with_deadband(*point)[0] == pytest.approx(offset)
    assert room.apply(TargetTemps(heat=20.0, cool=22.0), NOON).cool == 22.0


def test_sensitivity_shading_and_the_rooms_own_limit():
    plain = Sky().settle().apply(BASE, NOON).heat
    assert Sky().settle(room={"adaptive_comfort_sensitivity": 2.0}).apply(BASE, NOON).heat > plain
    assert Sky().settle(room={"adaptive_comfort_sensitivity": 0.0}).apply(BASE, NOON) == BASE
    assert Sky().settle(shading=0.15).apply(BASE, NOON) == BASE
    assert Sky().settle(room={"adaptive_comfort_max_offset": 0.1}).apply(BASE, NOON).heat == 20.1
    assert Sky().settle(room={"adaptive_comfort_max_offset": 0}).apply(BASE, NOON) == BASE


def test_orientation_from_the_room_or_its_covers():
    def offset(**room):
        return Sky().settle(room=room).describe(BASE, BASE, 20)["solar_offset"]

    south = offset(adaptive_comfort_exposure="south")
    assert south == offset(cover_orientations={"cover.a": 180})
    assert south > offset() > offset(adaptive_comfort_exposure="north") > 0
    assert offset(adaptive_comfort_exposure=["south"]) == south


def test_windows_east_and_west_miss_little_sun_at_noon_and_more_in_the_morning():
    def offset(start, **room):
        return Sky(start=start).settle(room=room).describe(BASE, BASE, 20)["solar_offset"]

    both = {"adaptive_comfort_exposure": ["east", "west"]}
    assert offset(NOON, **both) == offset(NOON, cover_orientations={"a": 90, "b": 270})
    assert offset(NOON, **both) < offset(NOON) < offset(NOON, adaptive_comfort_exposure=["south"])
    morning = NOON - 2 * HOUR
    assert offset(morning, **both) > offset(NOON, **both) * offset(morning) / offset(NOON)


def test_lost_weather_fades_instead_of_jumping():
    sky = Sky()
    before = sky.settle().apply(BASE, NOON).heat
    del sky.states["weather.home"]
    sky.now += 60
    room = sky.cycle()
    assert room.apply(BASE, sky.now).heat == before
    assert room.describe(BASE, BASE, 20)["confidence"] == "none"
    sky.now += 2 * HOUR
    assert sky.settle(minutes=115).apply(BASE, sky.now) == BASE


def test_a_lost_sky_also_fades_out_of_the_plan_whatever_the_old_forecast_says():
    sky = Sky(forecast=[100] * 24)
    sky.settle()
    del sky.states["weather.home"]
    sky.now += 2 * HOUR
    room = sky.settle(minutes=115)
    assert room.apply(BASE, sky.now) == BASE
    assert room.apply(BASE, sky.now + HOUR) == BASE


def test_a_measured_sky_within_its_tolerance_is_not_missed_in_the_plan_either():
    june = datetime(2026, 6, 17, 10, 0, tzinfo=UTC).timestamp()  # a high sun makes the gap visible
    sky = Sky(start=june)
    sky.states["sensor.sun"] = sensor(str(0.91 * sky.manager.clear_sky(june)), "W/m²")
    room = sky.settle(settings={"adaptive_comfort_irradiance_sensor": "sensor.sun"})
    assert room.describe(BASE, BASE, 20)["sky_source"] == "irradiance_sensor"
    assert [room.apply(BASE, june + i * 900) for i in range(5)] == [BASE] * 5


def test_the_radiant_part_is_opt_in_and_knows_a_wall_sensor():
    cold = {"cloud": 0, "outdoor": -8.0}
    assert Sky(**cold).settle().apply(BASE, NOON) == BASE
    on = {"adaptive_comfort_radiant_enabled": True}
    room = Sky(**cold).settle(settings=on)
    assert room.apply(BASE, NOON).heat > 20
    estimate = room.describe(BASE, room.apply(BASE, NOON), 20.0)
    assert (estimate["cause"], estimate["surface_measured"]) == ("radiant", False)
    assert estimate["operative_estimate"] < 20
    sky = Sky(cloud=0, outdoor=10.0)
    sky.states["sensor.wall"] = SimpleNamespace(state="14", attributes={"unit_of_measurement": "°C"})
    room = sky.settle(settings=on, room={"adaptive_comfort_surface_sensor": "sensor.wall"})
    assert room.apply(BASE, NOON).heat > 20
    assert room.describe(BASE, BASE, 20)["surface_measured"] is True


@pytest.mark.parametrize("state", ["unavailable", "nan", "abc", "900"])
def test_a_bad_wall_sensor_is_left_out(state):
    sky = Sky()
    sky.states["sensor.wall"] = SimpleNamespace(state=state, attributes={"unit_of_measurement": "°C"})
    assert sky.manager.read_surface({"adaptive_comfort_surface_sensor": "sensor.wall"}) is None


def test_a_fahrenheit_wall_sensor():
    sky = Sky(fahrenheit=True)
    sky.states["sensor.wall"] = SimpleNamespace(state="59", attributes={"unit_of_measurement": "°F"})
    value = sky.manager.read_surface({"adaptive_comfort_surface_sensor": "sensor.wall"})
    assert value == pytest.approx(15.0)


def test_a_restart_goes_on_where_it_was_and_an_old_state_starts_from_zero():
    sky = Sky()
    before = sky.settle().apply(BASE, NOON)
    saved = sky.manager.get_state()
    again = Sky(start=NOON + 120)
    again.manager.load_state(saved, again.now)
    assert again.cycle().apply(BASE, again.now) == before
    late = Sky(start=NOON + 2 * HOUR)
    late.manager.load_state(saved, late.now)
    assert late.cycle().apply(BASE, late.now) == BASE


@pytest.mark.parametrize(
    "saved", [None, [], {"rooms": 3}, {"rooms": {"r": [1]}}, {"outdoor": 3}, {"rooms": {"r": None}}]
)
def test_a_broken_saved_state_is_ignored(saved):
    sky = Sky()
    sky.manager.load_state(saved, NOON)
    assert sky.manager.get_state() == {}


def test_rooms_without_the_feature_leave_nothing_behind():
    sky = Sky()
    sky.settle()
    sky.cycle(room={"adaptive_comfort_mode": "off"})
    assert sky.manager.get_state() == {}


# -- The sky, read once for all rooms --


def read(states, **settings):
    sky = Sky()
    sky.states.clear()
    sky.states.update(states)
    return sky.weather.read_sky({"weather_entity": "weather.home", **settings})


def sensor(state, unit=None, **kwargs):
    return SimpleNamespace(state=state, attributes={"unit_of_measurement": unit}, **kwargs)


def test_the_best_source_wins_and_bad_ones_fall_through():
    states = {
        "weather.home": SimpleNamespace(state="sunny", attributes={"cloud_coverage": 30}),
        "sensor.cloud": sensor("70", "%"),
        "sensor.sun": sensor("0.2", "kW/m²"),
    }
    chosen = {
        "adaptive_comfort_cloud_sensor": "sensor.cloud",
        "adaptive_comfort_irradiance_sensor": "sensor.sun",
    }
    assert read(states, **chosen)[:3] == ("irradiance_sensor", 200.0, None)
    assert read({**states, "sensor.sun": sensor("0.2", "kW/m2")}, **chosen)[:3] == ("irradiance_sensor", 200.0, None)
    for bad in (
        sensor("12000", "lx"),
        sensor("200"),
        sensor("-5", "W/m²"),
        sensor("inf", "W/m²"),
        sensor("unavailable"),
    ):
        assert read({**states, "sensor.sun": bad}, **chosen)[:3] == ("cloud_sensor", None, 70.0)
    for bad in ("nan", "130", "unknown", "cloudy"):
        assert (
            read({**states, "sensor.cloud": sensor(bad, "%")}, adaptive_comfort_cloud_sensor="sensor.cloud").cloud == 30
        )


def test_the_condition_is_a_weak_fallback_and_an_unknown_sky_is_neither_clear_nor_covered():
    cloudy = SimpleNamespace(state="cloudy", attributes={"cloud_coverage": None})
    assert read({"weather.home": cloudy})[:3] == ("condition", None, 80.0)
    for state in ("windy", "unavailable"):
        assert read({"weather.home": SimpleNamespace(state=state, attributes={})}).source == "none"
    sky = Sky()
    sky.clouds(None, "cloudy")
    weak = sky.settle().describe(BASE, BASE, 20)
    assert weak["confidence"] == "low"
    assert 0 < weak["solar_offset"] < Sky(cloud=80).settle().describe(BASE, BASE, 20)["solar_offset"]


def test_old_readings_do_not_count():
    now = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
    old = SimpleNamespace(state="cloudy", attributes={"cloud_coverage": 100}, last_reported=now - timedelta(hours=3))
    with patch(UTCNOW, return_value=now):
        assert read({"weather.home": old})[:] == ("none", None, None, True)


def test_forecast_hours_are_found_by_their_time():
    sky = Sky()
    start = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
    sky.weather._outdoor_forecast = [
        {"datetime": (start + timedelta(hours=2)).isoformat(), "cloud_coverage": 90, "temperature": 5.0},
        {"datetime": start.isoformat(), "cloud_coverage": 10, "temperature": 7.0},
        {"datetime": (start + timedelta(hours=1)).isoformat(), "cloud_coverage": None, "condition": "rainy"},
        {"datetime": "soon", "cloud_coverage": 50},
        {"cloud_coverage": 50},
    ]
    at = sky.weather.forecast_hour
    assert at(start.timestamp() - 1) is None
    assert (at(start.timestamp() + 1800).cloud, at(start.timestamp() + 1800).temperature) == (10, 7.0)
    assert (at(start.timestamp() + 5400).cloud, at(start.timestamp() + 5400).guessed) == (90, True)
    assert at(start.timestamp() + 7200).cloud == 90
    assert at(start.timestamp() + 6 * HOUR) is None


def test_a_room_held_for_pets_gets_no_offset_even_after_the_expected_return():
    """Pet Comfort Mode contract: pets_only means 0, live, in the planner and in the forecast.

    After a known return the planner already plans the human target; the offset stays out of it
    until the room's own reason is a comfort one again (one cycle after the people are back).
    """
    pets, back = TargetTemps(heat=17.0, cool=None), NOON + HOUR
    room = Sky(forecast=[100] * 24).settle(reason="pets_only")
    ahead = room.wrap(lambda ts: pets if ts < back else BASE)
    assert room.apply(pets, NOON) == pets
    assert ahead(NOON + 600) == pets
    assert ahead(back + 600) == BASE
