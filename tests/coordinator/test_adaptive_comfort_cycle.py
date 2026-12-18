"""Adaptive Thermal Comfort inside real coordinator cycles."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind import coordinator as coordinator_module
from custom_components.roommind.const import TargetTemps

from .test_device_holds import AC, AREA
from .test_device_holds_cycle import Cycle

NOON = datetime(2026, 12, 17, 11, 0, tzinfo=UTC).timestamp()
ON = {"adaptive_comfort_enabled": True, "weather_entity": "weather.home"}


class ComfortRoom(Cycle):
    """Cycles at a fixed noon under a covered sky, with the smoothing already settled."""

    def __init__(self, hass, entry, *, cloud=100, room=20.9, outdoor=9.0, settled=True, config=None, **settings):
        super().__init__(hass, entry, **settings)
        self.room.update(config or {})
        hass.config.latitude, hass.config.longitude = 44.5, 11.3
        self.now = NOON
        self.weather(room=room, outdoor=outdoor)
        self.states["weather.home"] = SimpleNamespace(state="cloudy", attributes={"cloud_coverage": cloud})
        self.resolvers = []
        if settled:
            settings = self.store.get_settings()
            settings["adaptive_comfort_state"] = {"rooms": {AREA: [0.45, 0.0, 0.4, NOON - 30]}}

    @contextmanager
    def clock(self):
        real = coordinator_module.MPCController

        def controller(*args, **kwargs):
            self.resolvers.append(kwargs["target_resolver"])
            return real(*args, **kwargs)

        utc = datetime.fromtimestamp(self.now, tz=UTC)
        with (
            patch("time.time", lambda: self.now),
            patch("homeassistant.util.dt.now", lambda tz=None: utc.astimezone(tz or dt_util.get_default_time_zone())),
            patch.object(coordinator_module, "MPCController", controller),
        ):
            yield

    async def run(self):
        with self.clock():
            return await self.cycle()

    def set_temperatures(self, entity_id=AC):
        return [d["temperature"] for _, s, d in self.calls if s == "set_temperature" and d["entity_id"] == entity_id]


@pytest.mark.asyncio
async def test_without_the_feature_nothing_is_added(hass, mock_config_entry):
    state = await ComfortRoom(hass, mock_config_entry, weather_entity="weather.home").run()
    assert state["adaptive_comfort"] is None
    assert state["heat_target"] == state["base_heat_target"] == 21.0


@pytest.mark.asyncio
async def test_a_covered_day_raises_the_target_and_keeps_the_users_own(hass, mock_config_entry):
    home = ComfortRoom(hass, mock_config_entry, **ON)
    state = await home.run()
    assert (state["base_heat_target"], state["heat_target"]) == (21.0, 21.4)
    assert state["adaptive_comfort"]["cause"] == "solar"
    assert state["current_temp"] == 20.9  # the measurement is never touched
    assert home.room["comfort_heat"] == 21.0
    for call in home.store.async_update_room.call_args_list:
        assert not {"comfort_heat", "eco_heat", "override_heat"} & set(call.args[-1])


@pytest.mark.asyncio
async def test_the_offset_can_start_heating_the_base_target_would_not(hass, mock_config_entry):
    """20.9 °C at a target of 21.0 is inside the bang-bang band; at 21.4 it is not."""
    off = ComfortRoom(hass, mock_config_entry, weather_entity="weather.home")
    await off.run()
    assert not off.started(AC)
    on = ComfortRoom(hass, mock_config_entry, **ON)
    await on.run()
    assert on.started(AC)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config",
    [
        {},
        {"night_mode_enabled": True, "night_start": "11:30", "night_end": "20:00", "night_ramp_minutes": 120},
        {"override_heat": 22.0, "override_until": NOON + 1800, "override_type": "custom"},
        {"cover_orientations": {"cover.a": 180}},
        {"adaptive_comfort_mode": "off"},
    ],
)
async def test_the_planner_starts_at_the_live_target(hass, mock_config_entry, config):
    home = ComfortRoom(hass, mock_config_entry, config=config, **ON)
    state = await home.run()
    [resolver] = home.resolvers
    ahead = resolver(NOON)
    assert ahead.heat == pytest.approx(state["heat_target"])
    assert ahead.cool == pytest.approx(state["cool_target"])


@pytest.mark.asyncio
async def test_the_planner_gets_the_offset_after_an_override_ends(hass, mock_config_entry):
    config = {"override_heat": 22.0, "override_until": NOON + 1800, "override_type": "custom"}
    home = ComfortRoom(hass, mock_config_entry, config=config, **ON)
    state = await home.run()
    assert state["heat_target"] == 22.0
    [resolver] = home.resolvers
    assert resolver(NOON + 600).heat == 22.0
    assert 21.0 < resolver(NOON + 2400).heat <= 21.5


@pytest.mark.asyncio
async def test_the_season_gate_and_the_alarms_judge_the_users_target(hass, mock_config_entry):
    home = ComfortRoom(hass, mock_config_entry, **ON)
    seen = {}
    with (
        patch.object(home.coordinator, "_outdoor_gate_rescue", side_effect=lambda *a: seen.update(gate=a[2]) or {}),
        patch.object(home.coordinator, "_room_anomalies", side_effect=lambda *a: seen.update(alarm=a[4]) or []),
    ):
        await home.run()
    assert seen["gate"] == seen["alarm"] == TargetTemps(heat=21.0, cool=24.0)


@pytest.mark.asyncio
async def test_a_manual_mode_is_left_alone(hass, mock_config_entry):
    config = {"room_hvac_mode": "heat", "logical_heat_target": 21.5}
    state = await ComfortRoom(hass, mock_config_entry, config=config, **ON).run()
    assert state["heat_target"] == state["base_heat_target"]
    assert state["adaptive_comfort"]["suppressed_by"] == "manual_mode"


@pytest.mark.asyncio
async def test_a_deleted_room_is_forgotten(hass, mock_config_entry):
    home = ComfortRoom(hass, mock_config_entry, **ON)
    await home.run()
    assert AREA in home.coordinator.room_comfort
    with patch("homeassistant.helpers.entity_registry.async_get", return_value=MagicMock(entities={})):
        home.coordinator._forget_room(AREA)
    assert home.coordinator.room_comfort == {}
    assert home.coordinator.adaptive_comfort.get_state() == {}


def test_the_schedule_tells_comfort_from_the_rest():
    at = coordinator_module.RoomMindCoordinator._comfort_block_at
    assert at(None, None, None) is None
    assert at("schedule.a", None, None)(NOON) is True
    assert at("schedule.a", None, SimpleNamespace(state="unavailable"))(NOON) is True
    assert at("schedule.a", None, SimpleNamespace(state="off"))(NOON) is False
