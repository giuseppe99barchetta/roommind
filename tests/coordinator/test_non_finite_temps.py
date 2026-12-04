"""Non-finite temperatures never count as a reading (audit item 7)."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.coordinator import RoomMindCoordinator


def _hass(attributes: dict) -> MagicMock:
    hass = MagicMock()
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    state = MagicMock()
    state.state = "heat"
    state.attributes = attributes
    hass.states.get.return_value = state
    return hass


@pytest.mark.parametrize("bad", [math.nan, math.inf, "nan"])
def test_device_temperature_fallback_skips_non_finite(bad):
    owner = SimpleNamespace(hass=_hass({"current_temperature": bad}))
    room = {"devices": [{"entity_id": "climate.trv", "type": "trv"}]}
    assert RoomMindCoordinator._read_device_temp(owner, room) is None


def test_device_temperature_fallback_keeps_a_real_value():
    owner = SimpleNamespace(hass=_hass({"current_temperature": 0.0}))
    room = {"devices": [{"entity_id": "climate.trv", "type": "trv"}]}
    assert RoomMindCoordinator._read_device_temp(owner, room) == 0.0


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_weather_outdoor_fallback_skips_non_finite(bad):
    owner = SimpleNamespace(hass=_hass({"temperature": bad}), outdoor_temp=None)
    assert RoomMindCoordinator._resolve_outdoor_temp(owner, {"weather_entity": "weather.home"}) == (None, "none")


def test_weather_outdoor_fallback_keeps_a_real_value():
    owner = SimpleNamespace(hass=_hass({"temperature": 4.5}), outdoor_temp=None)
    assert RoomMindCoordinator._resolve_outdoor_temp(owner, {"weather_entity": "weather.home"}) == (4.5, "weather")


def test_an_int_beyond_the_float_range_is_no_reading():
    huge = 10**400
    device = SimpleNamespace(hass=_hass({"current_temperature": huge}))
    assert (
        RoomMindCoordinator._read_device_temp(device, {"devices": [{"entity_id": "climate.trv", "type": "trv"}]})
        is None
    )
    weather = SimpleNamespace(hass=_hass({"temperature": huge}), outdoor_temp=None)
    assert RoomMindCoordinator._resolve_outdoor_temp(weather, {"weather_entity": "weather.home"}) == (None, "none")
