"""A comfort score that remembers the last hours and says how far it can be trusted (P2)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.util import dt as dt_util

from .test_device_holds import AREA
from .test_heat_source_strategy_cycle import NOW, _home
from .test_power_wait_radiators import T0

STEP = 10 * 60  # one cycle every 10 minutes


async def _hours(home, temps, start=T0):
    state = None
    for i, temp in enumerate(temps):
        home.weather(room=temp, outdoor=5.0)
        with (
            patch(NOW, return_value=start + i * STEP),
            # storage and repairs are not what is tested (hours below target raise an anomaly)
            patch.object(home.coordinator, "async_save_statistics"),
            patch("custom_components.roommind.repairs.async_sync_room_issues"),
        ):
            state = await home.cycle()
    return state


@pytest.mark.asyncio
async def test_a_room_cold_for_hours_scores_below_one_warm_throughout(hass, mock_config_entry):
    cold = _home(hass, mock_config_entry)
    state = await _hours(cold, [21.0])
    heat = state["heat_target"]
    cold_state = await _hours(cold, [heat - 2.0] * 12 + [heat], start=T0 + 1e5)
    warm = _home(hass, mock_config_entry)
    warm_state = await _hours(warm, [heat] * 13, start=T0 + 1e5)
    assert (
        cold_state["comfort_score"]["target"]["status"] == warm_state["comfort_score"]["target"]["status"] == "reached"
    )
    assert cold_state["comfort_score"]["breakdown"]["below_target"]["status"] == "often"
    assert warm_state["comfort_score"]["breakdown"]["below_target"] == {"penalty": 0, "status": "ok"}
    assert cold_state["comfort_score"]["score"] < warm_state["comfort_score"]["score"]


@pytest.mark.asyncio
async def test_after_a_restart_the_score_says_its_history_is_short(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    state = await _hours(home, [21.0])
    quality = state["comfort_score"]["data_quality"]
    assert quality["level"] == "limited"
    assert "short_history" in quality["reasons"]
    assert state["comfort_score"]["breakdown"]["below_target"]["status"] == "unknown"


def _now(home, room, state, raw):
    with patch(NOW, return_value=5_000_000.0):
        return home.coordinator._comfort_history_now(AREA, room, state, raw)


_STATE = {"current_temp": 21.0, "heat_target": 21.0, "cool_target": 25.0, "current_humidity": 50.0}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skip", [{"window_open": True}, {"window_pending": True}, {"force_off": True}, {"current_temp": None}]
)
async def test_only_a_room_meant_to_be_at_its_target_is_recorded(hass, mock_config_entry, skip):
    home = _home(hass, mock_config_entry)
    _now(home, {}, {**_STATE, **skip}, 21.0)
    assert home.coordinator._comfort_history[AREA].summary(5_000_000.0 + 60).minutes == 0


@pytest.mark.asyncio
async def test_a_room_without_its_own_sensor_reads_the_device(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    _, quality = _now(home, {}, _STATE, 21.0)
    assert "device_sensor" in quality["reasons"]


@pytest.mark.asyncio
async def test_a_dropped_sensor_held_from_the_cache_is_stale(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    _, quality = _now(home, {"temperature_sensor": "sensor.t"}, _STATE, None)
    assert quality["reasons"][0] == "stale_sensor"


@pytest.mark.asyncio
@pytest.mark.parametrize(("hours", "stale"), [(3, True), (1, False)])
async def test_a_silent_sensor_is_stale(hass, mock_config_entry, hours, stale):
    home = _home(hass, mock_config_entry)
    home.states["sensor.t"] = SimpleNamespace(
        state="21.0", attributes={}, last_reported=dt_util.utcnow() - timedelta(hours=hours)
    )
    _, quality = _now(home, {"temperature_sensor": "sensor.t"}, _STATE, 21.0)
    assert ("stale_sensor" in quality["reasons"]) is stale


@pytest.mark.asyncio
async def test_history_judges_by_the_same_targets_as_the_score(hass, mock_config_entry):
    """A heat-only room at 27 °C is too warm for comfort, as the instant score says too."""
    home = _home(hass, mock_config_entry)
    for i in range(13):
        with patch(NOW, return_value=5_000_000.0 + i * STEP):
            home.coordinator._comfort_history_now(
                AREA, {"climate_mode": "heat_only"}, {**_STATE, "current_temp": 27.0}, 27.0
            )
    assert home.coordinator._comfort_history[AREA].summary(5_000_000.0 + 13 * STEP).outside_share == 1.0


@pytest.mark.asyncio
async def test_a_removed_room_forgets_its_history(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    _now(home, {}, _STATE, 21.0)
    with patch("homeassistant.helpers.entity_registry.async_get"):
        home.coordinator._forget_room(AREA)
    assert AREA not in home.coordinator._comfort_history


@pytest.mark.asyncio
async def test_a_dropped_sensor_adds_no_history(hass, mock_config_entry):
    home = _home(hass, mock_config_entry)
    _now(home, {"temperature_sensor": "sensor.t"}, _STATE, None)  # the cache stands in
    assert home.coordinator._comfort_history[AREA].summary(5_000_000.0 + 60).minutes == 0
