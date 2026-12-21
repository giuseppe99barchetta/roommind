"""Tests for the sensor platform."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.roommind.const import DOMAIN
from custom_components.roommind.sensor import (
    RoomMindACEfficiencySensor,
    RoomMindComfortScoreSensor,
    RoomMindEnergyCostTodaySensor,
    RoomMindEnergyTodaySensor,
    RoomMindModeSensor,
    RoomMindPowerSensor,
    RoomMindPredictedEnergyConfidenceSensor,
    RoomMindPredictedEnergyCostSensor,
    RoomMindPredictedEnergySensor,
    RoomMindPredictedPowerSensor,
    RoomMindTargetTemperatureSensor,
    _create_room_entities,
    async_setup_entry,
)


def _make_coordinator(rooms_data=None):
    """Build a mock coordinator with data dict."""
    coordinator = MagicMock()
    coordinator.data = {"rooms": rooms_data or {}}
    return coordinator


@pytest.mark.asyncio
async def test_setup_entry_creates_entities(hass, mock_config_entry, store):
    """Entities are created for each existing room."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {
        mock_config_entry.entry_id: coordinator,
        "store": store,
    }
    add_entities = MagicMock()

    await async_setup_entry(hass, mock_config_entry, add_entities)

    # Callback stored on coordinator
    assert coordinator.async_add_entities is add_entities
    add_entities.assert_called_once()
    entities = add_entities.call_args[0][0]
    room_entities = [e for e in entities if getattr(e, "_area_id", None) == "room_a"]
    assert len(room_entities) == 9
    assert not any(isinstance(e, RoomMindPowerSensor) for e in room_entities)
    assert not any(isinstance(e, RoomMindEnergyTodaySensor) for e in room_entities)


@pytest.mark.asyncio
async def test_setup_entry_no_rooms(hass, mock_config_entry, store):
    """No entities created when store has no rooms."""
    await store.async_load()

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {
        mock_config_entry.entry_id: coordinator,
        "store": store,
    }
    add_entities = MagicMock()

    await async_setup_entry(hass, mock_config_entry, add_entities)

    assert coordinator.async_add_entities is add_entities
    add_entities.assert_called_once()
    assert all(getattr(e, "_area_id", None) is None for e in add_entities.call_args[0][0])


@pytest.mark.asyncio
async def test_setup_entry_multiple_rooms(hass, mock_config_entry, store):
    """Entities created for each room."""
    await store.async_load()
    await store.async_save_room("room_a", {"thermostats": ["climate.trv1"]})
    await store.async_save_room("room_b", {"thermostats": ["climate.trv2"]})

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {
        mock_config_entry.entry_id: coordinator,
        "store": store,
    }
    add_entities = MagicMock()

    await async_setup_entry(hass, mock_config_entry, add_entities)

    entities = add_entities.call_args[0][0]
    assert sum(getattr(e, "_area_id", None) in {"room_a", "room_b"} for e in entities) == 18


def test_create_room_entities():
    """_create_room_entities returns target temp and mode sensors."""
    coordinator = _make_coordinator()
    entities = _create_room_entities(coordinator, "room_a")
    assert len(entities) == 9
    assert isinstance(entities[0], RoomMindTargetTemperatureSensor)
    assert isinstance(entities[1], RoomMindModeSensor)
    assert not any(isinstance(e, RoomMindPowerSensor) for e in entities)
    assert not any(isinstance(e, RoomMindEnergyTodaySensor) for e in entities)
    assert not any(isinstance(e, RoomMindPredictedPowerSensor) for e in entities)
    assert not any(isinstance(e, RoomMindPredictedEnergySensor) for e in entities)
    assert not any(isinstance(e, RoomMindPredictedEnergyConfidenceSensor) for e in entities)


def test_target_temp_sensor_value():
    """Target temperature sensor returns value from room data."""
    coordinator = _make_coordinator({"room_a": {"target_temp": 21.5}})
    sensor = RoomMindTargetTemperatureSensor(coordinator, "room_a")
    assert sensor.native_value == 21.5


def test_target_temp_sensor_missing_room():
    """Target temperature sensor returns None when room is missing."""
    coordinator = _make_coordinator({})
    sensor = RoomMindTargetTemperatureSensor(coordinator, "room_a")
    assert sensor.native_value is None


def test_target_temp_sensor_missing_key():
    """Target temperature sensor returns None when key is missing."""
    coordinator = _make_coordinator({"room_a": {"mode": "idle"}})
    sensor = RoomMindTargetTemperatureSensor(coordinator, "room_a")
    assert sensor.native_value is None


def test_mode_sensor_value():
    """Mode sensor returns value from room data."""
    coordinator = _make_coordinator({"room_a": {"mode": "heating"}})
    sensor = RoomMindModeSensor(coordinator, "room_a")
    assert sensor.native_value == "heating"


def test_mode_sensor_shows_dehumidification_without_changing_thermal_mode():
    coordinator = _make_coordinator({"room_a": {"mode": "idle", "humidity_action": "dehumidifying"}})
    assert RoomMindModeSensor(coordinator, "room_a").native_value == "dehumidifying"


def test_mode_sensor_preserves_heating_during_dehumidification():
    coordinator = _make_coordinator({"room_a": {"mode": "heating", "humidity_action": "dehumidifying"}})
    assert RoomMindModeSensor(coordinator, "room_a").native_value == "heating"


def test_mode_sensor_defaults_to_idle():
    """Mode sensor defaults to 'idle' when key is missing."""
    coordinator = _make_coordinator({"room_a": {"target_temp": 21.0}})
    sensor = RoomMindModeSensor(coordinator, "room_a")
    assert sensor.native_value == "idle"


def test_mode_sensor_missing_room():
    """Mode sensor returns 'idle' when room is missing."""
    coordinator = _make_coordinator({})
    sensor = RoomMindModeSensor(coordinator, "room_a")
    assert sensor.native_value == "idle"


def test_sensor_unique_id():
    """Sensors have correct unique_id format."""
    coordinator = _make_coordinator()
    temp_sensor = RoomMindTargetTemperatureSensor(coordinator, "room_a")
    mode_sensor = RoomMindModeSensor(coordinator, "room_a")
    assert temp_sensor.unique_id == f"{DOMAIN}_room_a_target_temp"
    assert mode_sensor.unique_id == f"{DOMAIN}_room_a_mode"


def test_sensor_entity_id():
    """Sensors have correct entity_id format."""
    coordinator = _make_coordinator()
    temp_sensor = RoomMindTargetTemperatureSensor(coordinator, "room_a")
    mode_sensor = RoomMindModeSensor(coordinator, "room_a")
    assert temp_sensor.entity_id == f"sensor.{DOMAIN}_room_a_target_temp"
    assert mode_sensor.entity_id == f"sensor.{DOMAIN}_room_a_mode"


def test_energy_entities_require_configured_ac_power_sensor():
    coordinator = _make_coordinator()
    plain = {"area_id": "sala", "devices": [{"entity_id": "climate.ac", "type": "ac"}]}
    measured = {
        "area_id": "sala",
        "devices": [
            {
                "entity_id": "climate.ac",
                "type": "ac",
                "power_sensor_entity_id": "sensor.ac_power",
            }
        ],
    }
    outdoor = {**measured, "is_outdoor": True}

    assert len(_create_room_entities(coordinator, "sala", plain)) == 9
    assert len(_create_room_entities(coordinator, "sala", measured)) == 17
    assert len(_create_room_entities(coordinator, "terrazzo", outdoor)) == 9


def test_energy_prediction_confidence_sensor_value():
    coordinator = _make_coordinator({"room_a": {"energy_prediction_confidence": "medium"}})
    sensor = RoomMindPredictedEnergyConfidenceSensor(coordinator, "room_a")
    assert sensor.native_value == "medium"


def test_predicted_energy_sensor_has_no_state_class():
    sensor = RoomMindPredictedEnergySensor(_make_coordinator(), "room_a")
    assert sensor.state_class is None


def test_energy_cost_sensors_use_live_euro_values():
    coordinator = _make_coordinator({"room_a": {"energy_cost_today_eur": 1.42, "predicted_energy_cost_1h_eur": 0.3}})
    assert RoomMindEnergyCostTodaySensor(coordinator, "room_a").native_value == 1.42
    assert RoomMindPredictedEnergyCostSensor(coordinator, "room_a").native_value == 0.3


def test_ac_efficiency_sensor_exposes_diagnostic_context():
    coordinator = _make_coordinator(
        {
            "room_a": {
                "ac_efficiency_status": "possible_issue",
                "ac_efficiency_reason": "same_power_low_response",
                "ac_thermal_rate_c_per_h": 0.2,
                "ac_efficiency_outdoor_delta_c": 6.0,
                "ac_efficiency_target_delta_c": 2.0,
                "ac_efficiency_samples": 14,
                "ac_efficiency_evidence": "sufficient",
                "heating_recovery": {"climate.ac": {"state": "active", "offset_k": 4.5}},
            }
        }
    )
    attrs = RoomMindACEfficiencySensor(coordinator, "room_a").extra_state_attributes
    assert attrs["reason"] == "same_power_low_response"
    assert attrs["learning_samples"] == 14
    assert attrs["ac_efficiency_evidence"] == "sufficient"
    assert attrs["heating_recovery"] == {"climate.ac": {"state": "active", "offset_k": 4.5}}


def test_ac_efficiency_sensor_uses_live_status():
    coordinator = _make_coordinator({"room_a": {"ac_efficiency_status": "possible_issue"}})
    assert RoomMindACEfficiencySensor(coordinator, "room_a").native_value == "possible_issue"


def test_room_entity_name_uses_display_name():
    coordinator = _make_coordinator()
    store = MagicMock()
    store.get_room.return_value = {"display_name": "Sala"}
    coordinator.hass.data = {DOMAIN: {"store": store}}

    entity = RoomMindPowerSensor(coordinator, "sala")

    assert entity._attr_name == "Sala AC Power"


def test_energy_cost_today_last_reset_is_local_midnight():
    """TOTAL cost-of-today must expose last_reset = local (HA tz) midnight (A6)."""
    from datetime import datetime
    from unittest.mock import patch
    from zoneinfo import ZoneInfo

    from homeassistant.components.sensor import SensorStateClass
    from homeassistant.util import dt as dt_util

    rome = ZoneInfo("Europe/Rome")
    dt_util.set_default_time_zone(rome)
    sensor = RoomMindEnergyCostTodaySensor(_make_coordinator(), "room_a")
    assert sensor.state_class == SensorStateClass.TOTAL

    def at(*utc):
        return patch("homeassistant.util.dt.now", return_value=datetime(*utc, tzinfo=dt_util.UTC).astimezone(rome))

    # 23:30 UTC on Jan 1 is already Jan 2 in Rome.
    with at(2026, 1, 1, 22, 30):
        assert sensor.last_reset == datetime(2026, 1, 1, tzinfo=rome)
    with at(2026, 1, 1, 23, 30):
        assert sensor.last_reset == datetime(2026, 1, 2, tzinfo=rome)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (None, "no_device"),
        ({"devices": [], "request": "comfort", "assigned_entity_id": None}, "no_device"),
        (
            {
                "devices": [{"entity_id": "h.d", "state": "on", "reason": None}],
                "request": "comfort",
                "assigned_entity_id": "h.d",
            },
            "running",
        ),
        ({"devices": [{"entity_id": "h.d", "state": "on", "reason": "manual"}], "request": None}, "manual"),
        (
            {"devices": [{"entity_id": "h.d", "state": "off", "reason": None, "commanded": True}], "request": "mold"},
            "starting",
        ),
        (
            {"devices": [{"entity_id": "h.d", "state": "off", "reason": "window_open"}], "request": "comfort"},
            "window_open",
        ),
        (
            {"devices": [{"entity_id": "h.d", "state": "off", "reason": "power_budget"}], "request": "comfort"},
            "power_budget",
        ),
        ({"devices": [{"entity_id": "h.d", "state": "off", "reason": "night"}], "request": None}, "night"),
        ({"devices": [{"entity_id": "h.d", "state": "off", "reason": None}], "request": None}, "idle"),
    ],
)
def test_dehumidifier_status_summary(status, expected):
    from custom_components.roommind.sensor import dehumidifier_status

    state, attributes = dehumidifier_status(status)
    assert state == expected
    assert "request" in attributes


def test_dehumidifier_status_prefers_assigned_device():
    from custom_components.roommind.sensor import dehumidifier_status

    state, attributes = dehumidifier_status(
        {
            "devices": [
                {"entity_id": "h.a", "state": "off", "reason": "window_open"},
                {"entity_id": "h.b", "state": "on", "reason": None, "target_humidity": 50},
            ],
            "request": "comfort",
            "assigned_entity_id": "h.b",
        }
    )
    assert state == "running"
    assert attributes["entity_id"] == "h.b"
    assert attributes["target_humidity"] == 50


def test_comfort_score_sensor_preserves_dashboard_score_and_reasons():
    assessment = {
        "score": 35,
        "label": "poor",
        "factors": {"temperature": 55, "humidity": 80},
        "breakdown": {
            "temperature": {"penalty": 45, "status": "below_target"},
            "humidity": {"penalty": 20, "status": "below_target"},
            "window": {"penalty": 0, "status": "closed"},
        },
    }
    coordinator = _make_coordinator(
        {"room_a": {"comfort_score": assessment, "mode": "heating", "compressor_protection_active": False}}
    )
    sensor = RoomMindComfortScoreSensor(coordinator, "room_a")
    assert sensor.native_value == 35
    assert sensor.entity_id == f"sensor.{DOMAIN}_room_a_comfort_score"
    assert sensor.unique_id == f"{DOMAIN}_room_a_comfort_score"
    attrs = sensor.extra_state_attributes
    assert attrs["breakdown"] == assessment["breakdown"]
    assert attrs["factors"] == assessment["factors"]
    assert attrs["advice_topics"] == ["thermal", "humidity"]
    assert attrs["mode"] == "heating"
    assert attrs["compressor_protection_active"] is False
    assert len(attrs["reasons"]) == 2
    assert attrs["data_quality"] is None  # an assessment without it says nothing about it
    assert attrs["data_quality_reasons"] == []
    assert attrs["target_status"] is None


def test_comfort_score_sensor_says_how_far_the_score_can_be_trusted():
    assessment = {
        "score": 92,
        "label": "excellent",
        "factors": {"below_target": 92},
        "breakdown": {
            "temperature": {"penalty": 0, "status": "on_target"},
            "below_target": {"penalty": 8, "status": "often"},
            "stability": {"penalty": 0, "status": "unknown"},
        },
        "target": {"status": "reached", "distance": 0.0},
        "data_quality": {"level": "limited", "reasons": ["device_sensor", "no_humidity"]},
    }
    sensor = RoomMindComfortScoreSensor(_make_coordinator({"room_a": {"comfort_score": assessment}}), "room_a")
    attrs = sensor.extra_state_attributes
    assert attrs["data_quality"] == "limited"
    assert attrs["data_quality_reasons"] == ["device_sensor", "no_humidity"]
    assert attrs["target_status"] == "reached"
    assert attrs["advice_topics"] == ["thermal"]


@pytest.mark.parametrize("room", [{}, {"comfort_score": None}, {"comfort_score": {"score": None}}])
def test_comfort_score_sensor_does_not_invent_missing_values(room):
    sensor = RoomMindComfortScoreSensor(_make_coordinator({"room_a": room}), "room_a")
    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}


def test_comfort_score_sensor_zero_is_valid():
    sensor = RoomMindComfortScoreSensor(_make_coordinator({"room_a": {"comfort_score": {"score": 0}}}), "room_a")
    assert sensor.native_value == 0


def test_dehumidifier_status_laundry_and_diagnostics():
    from custom_components.roommind.sensor import RoomMindDehumidifierStatusSensor, dehumidifier_status

    today = {"date": "2026-12-18", "run_min": 30, "night_min": 0, "cycles": 2, "energy_wh": 125, "energy": "estimated"}
    device = {
        "entity_id": "humidifier.d",
        "state": "on",
        "laundry_until": 5.0,
        "start_reason": "laundry",
        "today": today,
    }
    state, attributes = dehumidifier_status({"devices": [device]})
    assert state == "laundry"
    assert attributes["start_reason"] == "laundry" and attributes["today"] == today
    assert dehumidifier_status({"devices": [{"state": "off", "reason": "overdry"}]})[0] == "overdry"
    assert {"today", "yesterday"} <= RoomMindDehumidifierStatusSensor._unrecorded_attributes
