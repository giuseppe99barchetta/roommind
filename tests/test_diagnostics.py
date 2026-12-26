"""Tests for the diagnostics module."""

from __future__ import annotations

import time
from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest

from custom_components.roommind.const import DOMAIN
from custom_components.roommind.diagnostics import (
    _build_device_states,
    _build_model_info,
    async_get_config_entry_diagnostics,
)
from custom_components.roommind.managers.boiler_manager import BoilerManager
from custom_components.roommind.managers.window_manager import WindowManager
from custom_components.roommind.sensor import RoomMindBoilerOpenValvesSensor


def _make_estimator():
    """Build a mock ThermalEKF estimator."""
    est = MagicMock()
    est._x = [20.0, 0.5, 100.0, 80.0, 10.0, 0.3]
    est._n_updates = 200
    est._n_idle = 120
    est._n_heating = 60
    est._n_cooling = 20
    est._applicable_modes = {"idle", "heating"}
    est._P = [[0.01 * (i == j) for j in range(6)] for i in range(6)]
    est.prediction_std.return_value = 0.25
    est.confidence = 0.85
    rc = MagicMock()
    rc.Q_heat = 100.0
    rc.to_dict.return_value = {"alpha": 0.5, "beta_h": 100.0}
    est.get_model.return_value = rc
    return est


def _make_coordinator(
    rooms=None,
    outdoor_temp=5.0,
    outdoor_humidity=60,
    forecast=None,
    history_store=None,
    estimators=None,
    window_paused=None,
    window_open_since=None,
    window_closed_since=None,
    cover_states=None,
    heat_source_states=None,
    compressor_groups=None,
    compressor_states=None,
    valve_cycling=None,
    valve_last_actuation=None,
):
    """Build a mock coordinator with all manager attributes."""
    coordinator = MagicMock()
    coordinator.rooms = rooms or {}
    coordinator.outdoor_temp = outdoor_temp
    coordinator.outdoor_humidity = outdoor_humidity
    coordinator._weather_manager._outdoor_forecast = forecast or []
    coordinator._history_store = history_store
    coordinator._model_manager._estimators = estimators or {}

    # Window manager
    coordinator._window_manager = WindowManager()
    coordinator._window_manager._paused = window_paused or {}
    coordinator._window_manager._open_since = window_open_since or {}
    coordinator._window_manager._closed_since = window_closed_since or {}

    # Cover manager
    coordinator._cover_manager._states = cover_states or {}

    # Heat source states
    coordinator._heat_source_states = heat_source_states or {}

    # Compressor manager
    coordinator._compressor_manager._groups = compressor_groups or {}
    coordinator._compressor_manager._states = compressor_states or {}

    # Valve manager
    coordinator._valve_manager._cycling = valve_cycling or {}
    coordinator._valve_manager._last_actuation = valve_last_actuation or {}

    return coordinator


def test_build_model_info():
    """_build_model_info extracts correct fields from estimator."""
    est = _make_estimator()
    info = _build_model_info(est)

    assert info["alpha"] == 0.5
    assert info["beta_h"] == 100.0
    assert info["beta_c"] == 80.0
    assert info["n_updates"] == 200
    assert info["n_idle"] == 120
    assert info["n_heating"] == 60
    assert info["n_cooling"] == 20
    assert info["applicable_modes"] == ["heating", "idle"]  # sorted
    assert len(info["P_diagonal"]) == 6
    assert info["confidence"] == 0.85
    assert "model_params" in info


@pytest.mark.asyncio
async def test_diagnostics_no_store(hass, mock_config_entry):
    """Returns error when store is not loaded."""
    hass.data = {}
    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert result == {"error": "Integration not loaded"}


@pytest.mark.asyncio
async def test_diagnostics_no_store_in_domain(hass, mock_config_entry):
    """Returns error when domain data exists but no store."""
    hass.data[DOMAIN] = {}
    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert result == {"error": "Integration not loaded"}


@pytest.mark.asyncio
async def test_diagnostics_no_coordinator(hass, mock_config_entry):
    """Works without coordinator (live states empty)."""
    store = MagicMock()
    store.get_settings.return_value = {"presence_enabled": False}
    store.get_rooms.return_value = {"room_a": {"thermostats": ["climate.trv1"]}}
    hass.data[DOMAIN] = {"store": store}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["rooms"]["room_a"]["live"]["mode"] == "idle"
    assert result["rooms"]["room_a"]["live"]["current_temp"] is None
    assert "model" not in result["rooms"]["room_a"]
    assert result["outdoor"]["temp"] is None
    assert result["recent_history"] == {}


@pytest.mark.asyncio
async def test_diagnostics_with_coordinator_and_model(hass, mock_config_entry):
    """Full path with coordinator, rooms, and EKF model."""
    store = MagicMock()
    store.get_settings.return_value = {"presence_enabled": True, "presence_persons": ["person.alice"]}
    store.get_rooms.return_value = {"room_a": {"thermostats": ["climate.trv1"]}}

    est = _make_estimator()
    coordinator = _make_coordinator(
        rooms={
            "room_a": {
                "current_temp": 21.5,
                "current_humidity": 55,
                "target_temp": 21.0,
                "mode": "heating",
                "window_open": False,
                "mpc_active": True,
                "confidence": 0.9,
                "presence_away": False,
            }
        },
        estimators={"room_a": est},
    )

    alice_state = MagicMock()
    alice_state.state = "home"
    hass.states.get = MagicMock(return_value=alice_state)

    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["rooms"]["room_a"]["live"]["current_temp"] == 21.5
    assert result["rooms"]["room_a"]["live"]["mpc_active"] is True
    assert "model" in result["rooms"]["room_a"]
    assert result["outdoor"]["temp"] == 5.0
    assert result["outdoor"]["forecast_available"] is False
    assert result["presence"]["enabled"] is True
    assert result["presence"]["person_states"] == "**REDACTED**"


@pytest.mark.asyncio
@pytest.mark.parametrize("system", ["radiator", "underfloor"])
async def test_diagnostics_learned_afterglow_for_radiator_rooms(hass, mock_config_entry, system):
    """Radiator rooms export the learned afterglow (learning only, #493)."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {"heating_system_type": system}}
    est = _make_estimator()
    est.residual_scale = 2.345678
    est.residual_scale_n = 4
    est.residual_tau = 27.06
    coordinator = _make_coordinator(rooms={}, estimators={"room_a": est})
    hass.states.get = MagicMock(return_value=None)
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    model = (await async_get_config_entry_diagnostics(hass, mock_config_entry))["rooms"]["room_a"]["model"]

    if system == "radiator":
        assert model["residual_scale"] == 2.346
        assert model["residual_samples"] == 4
        assert model["residual_decay_minutes"] == 27.1
    else:
        assert "residual_scale" not in model


@pytest.mark.asyncio
async def test_diagnostics_room_without_estimator(hass, mock_config_entry):
    """Room without EKF estimator has no model key."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    coordinator = _make_coordinator(rooms={})

    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert "model" not in result["rooms"]["room_a"]


@pytest.mark.asyncio
async def test_diagnostics_history_store_with_rows(hass, mock_config_entry):
    """History data is included when history store is available."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    history_store = MagicMock()
    history_store.read_detail.return_value = [
        {
            "timestamp": "1000",
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "21.1",
        },
    ]

    coordinator = _make_coordinator(history_store=history_store)

    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert len(result["recent_history"]["room_a"]) == 1
    assert result["recent_history"]["room_a"][0]["ts"] == "1000"


@pytest.mark.asyncio
async def test_diagnostics_history_store_exception(hass, mock_config_entry):
    """History read exception returns empty list for that room."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    history_store = MagicMock()
    history_store.read_detail.side_effect = RuntimeError("disk error")

    coordinator = _make_coordinator(history_store=history_store)

    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert result["recent_history"]["room_a"] == []


@pytest.mark.asyncio
async def test_diagnostics_presence_person_unavailable(hass, mock_config_entry):
    """Person entity not found shows 'unavailable'."""
    store = MagicMock()
    store.get_settings.return_value = {
        "presence_enabled": True,
        "presence_persons": ["person.ghost"],
    }
    store.get_rooms.return_value = {}

    hass.states.get = MagicMock(return_value=None)
    hass.data[DOMAIN] = {"store": store}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert result["presence"]["person_states"] == "**REDACTED**"


@pytest.mark.asyncio
async def test_diagnostics_history_capped_at_240(hass, mock_config_entry):
    """History rows are capped at 240 per room."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    rows = [
        {
            "timestamp": str(i),
            "room_temp": "21.0",
            "outdoor_temp": "5.0",
            "target_temp": "21.0",
            "mode": "idle",
            "predicted_temp": "21.0",
        }
        for i in range(300)
    ]
    history_store = MagicMock()
    history_store.read_detail.return_value = rows

    coordinator = _make_coordinator(history_store=history_store)

    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert len(result["recent_history"]["room_a"]) == 240


# --- New tests for enhanced diagnostics ---


def test_build_device_states_with_ha_state(hass):
    """Device states include HA entity attributes."""
    state = MagicMock()
    state.state = "heat"
    state.attributes = {
        "hvac_mode": "heat",
        "hvac_modes": ["off", "heat", "cool", "fan_only"],
        "current_temperature": 21.5,
        "temperature": 22.0,
        "target_temp_low": None,
        "target_temp_high": None,
        "fan_mode": "low",
        "fan_modes": ["low", "medium", "high"],
    }
    hass.states.get = MagicMock(return_value=state)

    devices = [
        {"entity_id": "climate.ac1", "type": "ac", "role": "auto", "idle_action": "fan_only", "idle_fan_mode": "low"},
    ]

    with patch(
        "custom_components.roommind.diagnostics._last_commands",
        {"climate.ac1": {"service": "set_hvac_mode", "hvac_mode": "heat"}},
    ):
        result = _build_device_states(hass, devices)

    assert len(result) == 1
    dev = result[0]
    assert dev["entity_id"] == "climate.ac1"
    assert dev["type"] == "ac"
    assert dev["idle_action"] == "fan_only"
    assert dev["idle_fan_mode"] == "low"
    assert dev["ha_state"] == "heat"
    assert dev["hvac_modes"] == ["off", "heat", "cool", "fan_only"]
    assert dev["current_temperature"] == 21.5
    assert dev["fan_mode"] == "low"
    assert dev["last_command"] == {"service": "set_hvac_mode", "hvac_mode": "heat"}


def test_build_device_states_entity_not_found(hass):
    """Device with missing HA entity shows not_found."""
    hass.states.get = MagicMock(return_value=None)
    devices = [{"entity_id": "climate.gone", "type": "trv", "role": "auto"}]

    with patch("custom_components.roommind.diagnostics._last_commands", {}):
        result = _build_device_states(hass, devices)

    assert result[0]["ha_state"] == "not_found"
    assert "last_command" not in result[0]


@pytest.mark.asyncio
async def test_diagnostics_device_states_included(hass, mock_config_entry):
    """Device states are included in room diagnostics when devices exist."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {
        "room_a": {
            "devices": [
                {"entity_id": "climate.trv1", "type": "trv", "role": "auto"},
            ],
        }
    }

    state = MagicMock()
    state.state = "heat"
    state.attributes = {
        "hvac_mode": "heat",
        "hvac_modes": ["off", "heat"],
        "current_temperature": 20.0,
        "temperature": 21.0,
        "target_temp_low": None,
        "target_temp_high": None,
        "fan_mode": None,
        "fan_modes": [],
    }
    hass.states.get = MagicMock(return_value=state)

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert "device_states" in result["rooms"]["room_a"]
    assert len(result["rooms"]["room_a"]["device_states"]) == 1
    assert result["rooms"]["room_a"]["device_states"][0]["ha_state"] == "heat"


@pytest.mark.asyncio
async def test_diagnostics_window_state(hass, mock_config_entry):
    """Window manager state is included per room."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    now = time.time()
    coordinator = _make_coordinator(
        window_paused={"room_a": True},
        window_open_since={"room_a": now - 120},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    window = result["rooms"]["room_a"]["window"]
    assert window["paused"] is True
    assert 118 <= window["open_since"] <= 122


@pytest.mark.asyncio
async def test_diagnostics_cover_state(hass, mock_config_entry):
    """Cover manager state is included when cover exists."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    now = time.time()
    cover_state = MagicMock()
    cover_state.current_position = 80
    cover_state.last_commanded_position = 80
    cover_state.last_was_forced = False
    cover_state.last_change_ts = now - 300
    cover_state.user_override_until = now + 600

    coordinator = _make_coordinator(cover_states={"room_a": cover_state})
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cover = result["rooms"]["room_a"]["cover"]
    assert cover["current_position"] == 80
    assert cover["last_commanded_position"] == 80
    assert cover["last_was_forced"] is False
    assert 298 <= cover["last_change_ago_s"] <= 302
    assert 598 <= cover["user_override_remaining_s"] <= 602


@pytest.mark.asyncio
async def test_diagnostics_cover_state_no_override(hass, mock_config_entry):
    """Cover state without active override omits remaining_s."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    cover_state = MagicMock()
    cover_state.current_position = 100
    cover_state.last_commanded_position = None
    cover_state.last_was_forced = False
    cover_state.last_change_ts = 0
    cover_state.user_override_until = 0
    cover_state.owned = False
    cover_state.baseline_position = None

    coordinator = _make_coordinator(cover_states={"room_a": cover_state})
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cover = result["rooms"]["room_a"]["cover"]
    assert "user_override_remaining_s" not in cover
    assert "last_change_ago_s" not in cover
    assert cover["owned"] is False
    assert cover["baseline_position"] is None


@pytest.mark.asyncio
async def test_diagnostics_heat_source_routing(hass, mock_config_entry):
    """Heat source routing state is included when present."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    coordinator = _make_coordinator(heat_source_states={"room_a": "ac_only"})
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)
    assert result["rooms"]["room_a"]["heat_source_routing"] == "ac_only"


@pytest.mark.asyncio
async def test_diagnostics_compressor_groups(hass, mock_config_entry):
    """Compressor group state is included."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {}

    now = time.monotonic()
    group_cfg = MagicMock()
    group_cfg.min_run_seconds = 180
    group_cfg.min_off_seconds = 300

    group_state = MagicMock()
    group_state.active_members = {"climate.ac1"}
    group_state.compressor_on_since = now - 60
    group_state.compressor_off_since = None

    coordinator = _make_coordinator(
        compressor_groups={"g1": group_cfg},
        compressor_states={"g1": group_state},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cg = result["compressor_groups"]["g1"]
    assert cg["active_members"] == ["climate.ac1"]
    assert cg["min_run_s"] == 180
    assert cg["min_off_s"] == 300
    assert 58 <= cg["on_for_s"] <= 62
    assert "off_for_s" not in cg


@pytest.mark.asyncio
async def test_diagnostics_compressor_master_device(hass, mock_config_entry):
    """Compressor group with master device includes master fields in diagnostics."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {}

    now = time.monotonic()
    group_cfg = MagicMock()
    group_cfg.min_run_seconds = 180
    group_cfg.min_off_seconds = 300
    group_cfg.master_entity = "climate.boiler"
    group_cfg.conflict_resolution = "cooling_priority"
    group_cfg.action_script = "script.boiler_control"

    group_state = MagicMock()
    group_state.active_members = {"climate.ac1"}
    group_state.compressor_on_since = now - 60
    group_state.compressor_off_since = None
    group_state.master_action = "heating"
    group_state.master_on_since = now - 45

    coordinator = _make_coordinator(
        compressor_groups={"g1": group_cfg},
        compressor_states={"g1": group_state},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cg = result["compressor_groups"]["g1"]
    assert cg["master_entity"] == "climate.boiler"
    assert cg["master_action"] == "heating"
    assert cg["conflict_resolution"] == "cooling_priority"
    assert cg["action_script"] == "script.boiler_control"
    assert 43 <= cg["master_on_for_s"] <= 47


@pytest.mark.asyncio
async def test_diagnostics_valve_protection(hass, mock_config_entry):
    """Valve protection state is included."""
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {}

    now = time.time()
    coordinator = _make_coordinator(
        valve_cycling={"climate.trv1": now - 30},
        valve_last_actuation={"climate.trv1": now - 3600},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    valve = result["valve_protection"]
    assert 28 <= valve["currently_cycling"]["climate.trv1"] <= 32
    assert 3598 <= valve["last_actuation"]["climate.trv1"] <= 3602


@pytest.mark.asyncio
async def test_diagnostics_window_closed_since(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    now = time.time()
    coordinator = _make_coordinator(
        window_closed_since={"room_a": now - 60},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    window = result["rooms"]["room_a"]["window"]
    assert 58 <= window["closed_since"] <= 62


@pytest.mark.asyncio
async def test_diagnostics_compressor_off_since(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {}

    now = time.monotonic()
    group_cfg = MagicMock()
    group_cfg.min_run_seconds = 180
    group_cfg.min_off_seconds = 300
    group_cfg.master_entity = ""
    group_cfg.enforce_uniform_mode = False

    group_state = MagicMock()
    group_state.active_members = set()
    group_state.compressor_on_since = None
    group_state.compressor_off_since = now - 90

    coordinator = _make_coordinator(
        compressor_groups={"g1": group_cfg},
        compressor_states={"g1": group_state},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cg = result["compressor_groups"]["g1"]
    assert 88 <= cg["off_for_s"] <= 92
    assert "on_for_s" not in cg


@pytest.mark.asyncio
async def test_diagnostics_room_with_temperature_sensor(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {
        "room_a": {"temperature_sensor": "sensor.temp_living"},
    }

    sensor_state = MagicMock()
    sensor_state.state = "21.3"
    hass.states.get = MagicMock(return_value=sensor_state)

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["rooms"]["room_a"]["live"]["sensor_state"] == "21.3"


@pytest.mark.asyncio
async def test_diagnostics_room_with_temperature_sensor_not_found(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {
        "room_a": {"temperature_sensor": "sensor.missing"},
    }

    hass.states.get = MagicMock(return_value=None)

    coordinator = _make_coordinator()
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["rooms"]["room_a"]["live"]["sensor_state"] == "not_found"


@pytest.mark.asyncio
async def test_diagnostics_room_with_active_schedule(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {
        "room_a": {
            "schedules": [{"entity_id": "schedule.weekday"}],
        },
    }

    schedule_state = MagicMock()
    schedule_state.state = "on"
    hass.states.get = MagicMock(return_value=schedule_state)

    coordinator = _make_coordinator(
        rooms={"room_a": {"active_schedule_index": 0}},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    live = result["rooms"]["room_a"]["live"]
    assert live["schedule_entity"] == "schedule.weekday"
    assert live["schedule_state"] == "on"


@pytest.mark.asyncio
async def test_diagnostics_room_schedule_entity_not_found(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {
        "room_a": {
            "schedules": [{"entity_id": "schedule.missing"}],
        },
    }

    hass.states.get = MagicMock(return_value=None)

    coordinator = _make_coordinator(
        rooms={"room_a": {"active_schedule_index": 0}},
    )
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    live = result["rooms"]["room_a"]["live"]
    assert live["schedule_entity"] == "schedule.missing"
    assert live["schedule_state"] == "not_found"


@pytest.mark.asyncio
async def test_diagnostics_cover_with_last_command_ts(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {}}

    now = time.time()
    cover_state = MagicMock()
    cover_state.current_position = 50
    cover_state.last_commanded_position = 50
    cover_state.last_was_forced = True
    cover_state.last_change_ts = None
    cover_state.last_command_ts = now - 200
    cover_state.user_override_until = 0

    coordinator = _make_coordinator(cover_states={"room_a": cover_state})
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    cover = result["rooms"]["room_a"]["cover"]
    assert 198 <= cover["last_command_ago_s"] <= 202
    assert "last_change_ago_s" not in cover


@pytest.mark.asyncio
async def test_diagnostics_redacts_persons_and_notification_targets(hass, mock_config_entry):
    """Person entities, their states and notify targets never leave the diagnostics (B4)."""
    target = {"entity_id": "notify.mobile_app_phone", "person_entity": "person.anna", "notify_when": "always"}
    store = MagicMock()
    store.get_settings.return_value = {
        "presence_enabled": True,
        "presence_persons": ["person.anna"],
        "mold_notification_targets": [target],
        "mold_prevention_notify_targets": [target],
        "comfort_weight": 50,
    }
    store.get_rooms.return_value = {"room_a": {"thermostats": ["climate.trv1"], "presence_persons": ["person.anna"]}}
    hass.states.get = MagicMock(return_value=None)
    hass.data[DOMAIN] = {"store": store, "coordinator": _make_coordinator()}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    dumped = repr(result)
    assert "person.anna" not in dumped
    assert "mobile_app_phone" not in dumped
    assert result["settings"]["presence_persons"] == "**REDACTED**"
    assert result["settings"]["mold_notification_targets"] == "**REDACTED**"
    assert result["presence"]["persons"] == "**REDACTED**"
    assert result["presence"]["person_states"] == "**REDACTED**"
    assert result["settings"]["comfort_weight"] == 50
    assert result["presence"]["enabled"] is True


@pytest.mark.asyncio
async def test_diagnostics_exposes_outdoor_temp_source(hass, mock_config_entry):
    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {}
    coordinator = _make_coordinator()
    coordinator.outdoor_temp_source = "weather"
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["outdoor"]["temp_source"] == "weather"


@pytest.mark.asyncio
async def test_diagnostics_v2_location_rounded_and_entities_without_occupancy_timing(hass, mock_config_entry):
    """v2: whole-degree location, referenced entity states, no timing of occupancy sensors."""
    from datetime import datetime

    store = MagicMock()
    store.get_settings.return_value = {"presence_enabled": False}
    store.get_rooms.return_value = {
        "room_a": {
            "temperature_sensor": "sensor.t",
            "occupancy_sensors": ["binary_sensor.motion"],
            "window_sensors": ["binary_sensor.missing", "binary_sensor.pir"],
        }
    }
    hass.data[DOMAIN] = {"store": store}
    hass.config.latitude = 45.4642
    hass.config.longitude = 9.19
    changed = datetime.now(UTC)

    def _state(eid):
        if eid == "sensor.t":
            return MagicMock(state="20.5", attributes={"unit_of_measurement": "°C"}, last_changed=changed)
        if eid == "binary_sensor.motion":
            # an occupancy sensor without device_class (e.g. an input_boolean) must not leak either
            return MagicMock(state="on", attributes={}, last_changed=changed)
        if eid == "binary_sensor.pir":
            # a motion sensor referenced as something else is redacted by its device_class
            return MagicMock(state="on", attributes={"device_class": "motion"}, last_changed=changed)
        return None

    hass.states.get = MagicMock(side_effect=_state)
    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["schema_version"] == 2
    assert (result["integration"]["latitude"], result["integration"]["longitude"]) == (45, 9)
    entities = result["rooms"]["room_a"]["entities"]
    assert entities["sensor.t"]["state"] == "20.5" and "age_s" in entities["sensor.t"]
    assert entities["binary_sensor.motion"] == {"state": "redacted"}
    assert entities["binary_sensor.missing"] == {"state": "not_found"}
    assert entities["binary_sensor.pir"] == {"state": "redacted"}


def test_history_48h_leaves_occupancy_out():
    from custom_components.roommind.diagnostics import HISTORY_48H_FIELDS

    assert "occupancy" not in HISTORY_48H_FIELDS
    assert "room_temp" in HISTORY_48H_FIELDS


def _wm_coordinator():
    coordinator = MagicMock()
    coordinator._window_manager = WindowManager()
    return coordinator


def _states(**by_id):
    def get(eid):
        value = by_id.get(eid)
        if value is None:
            return None
        state, attrs = value
        return MagicMock(state=state, attributes=attrs)

    return MagicMock(side_effect=get)


def test_window_block_names_public_holder_and_hides_private_one(hass):
    """A contact holding the pause is named; a PIR configured as a window never appears."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    states = {"binary_sensor.door": "on", "binary_sensor.pir": "on"}
    wm.resolve_raw("room_a", states, private=frozenset({"binary_sensor.pir"}), public=frozenset({"binary_sensor.door"}))
    wm.update("room_a", True, 0, 180)
    hass.states.get = _states(
        **{"binary_sensor.door": ("on", {}), "binary_sensor.pir": ("on", {"device_class": "motion"})}
    )

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": list(states), "window_close_delay": 180})

    assert info["paused"] is True
    assert info["holding"] == ["binary_sensor.door"]
    assert info["sensors"]["binary_sensor.door"]["state"] == "on"
    assert info["sensors"]["binary_sensor.pir"] == {"redacted": True}
    assert info["last_holders"]["sensors"] == ["binary_sensor.door"]


def test_window_block_keeps_private_sensor_redacted_after_it_loses_its_class(hass):
    """Observed as a motion sensor, then unavailable without device_class: still redacted."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    wm.resolve_raw("room_a", {"binary_sensor.pir": "on"}, private=frozenset({"binary_sensor.pir"}))
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {"binary_sensor.pir": "unavailable"})
    hass.states.get = _states(**{"binary_sensor.pir": ("unavailable", {})})

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": ["binary_sensor.pir"]})

    assert info["sensors"]["binary_sensor.pir"] == {"redacted": True}
    assert info["holding"] == []
    assert info["last_holders"] is None  # not even the time a private sensor held the pause


def test_window_block_hides_holder_removed_from_occupancy_mid_countdown(hass):
    """A helper that was an occupancy sensor while it held the pause stays out of last_holders."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    eid = "input_boolean.helper"
    wm.resolve_raw("room_a", {eid: "on"}, private=frozenset({eid}))
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {eid: "off"}, public=frozenset({eid}))  # now only a window sensor
    wm.update("room_a", False, 0, 180)
    hass.states.get = _states(**{eid: ("off", {})})

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": [eid], "window_close_delay": 180})

    assert info["paused"] is True and info["unlock_in"] is not None
    assert info["last_holders"] is None


def test_window_block_explains_a_public_contact_dropout(hass):
    """Two contacts drop out after opposite readings: only the open one holds, both show their dropout."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    public = frozenset({"binary_sensor.a", "binary_sensor.b"})
    wm.resolve_raw("room_a", {"binary_sensor.a": "on", "binary_sensor.b": "off"}, public=public)
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {"binary_sensor.a": "unavailable", "binary_sensor.b": "unavailable"})
    hass.states.get = _states(**{"binary_sensor.a": ("unavailable", {}), "binary_sensor.b": ("unavailable", {})})

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": sorted(public)})

    assert info["holding"] == ["binary_sensor.a"]
    assert info["sensors"]["binary_sensor.a"]["last_known"] == "open"
    assert info["sensors"]["binary_sensor.b"]["last_known"] == "closed"
    assert info["sensors"]["binary_sensor.a"]["unavailable_for"] == 0


def test_window_block_hides_another_rooms_occupancy_helper(hass):
    """An occupancy helper of room A used as a window in room B stays private in B's export."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    eid = "input_boolean.someone_home"
    wm.resolve_raw("room_b", {eid: "on"}, private=frozenset({eid}))
    wm.update("room_b", True, 0, 180)
    hass.states.get = _states(**{eid: ("on", {})})

    info = _build_window_state(hass, coordinator, "room_b", {"window_sensors": [eid]}, {eid})

    assert info["sensors"][eid] == {"redacted": True}
    assert info["holding"] == []
    assert info["last_holders"] is None


def test_window_block_later_private_class_vetoes_an_old_public_holder(hass):
    """Public holder, closed, then a motion class, then a dropout without it: the old record stays hidden."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    eid = "binary_sensor.contact"
    wm.resolve_raw("room_a", {eid: "on"}, public=frozenset({eid}))
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {eid: "off"}, private=frozenset({eid}))  # now reports as motion
    wm.update("room_a", False, 0, 180)
    wm.resolve_raw("room_a", {eid: "unavailable"})
    hass.states.get = _states(**{eid: ("unavailable", {})})

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": [eid], "window_close_delay": 180})

    assert info["sensors"][eid] == {"redacted": True}
    assert info["last_holders"] is None


def test_window_block_mixed_holders_keep_the_time_for_the_public_one(hass):
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    states = {"binary_sensor.door": "on", "binary_sensor.pir": "on"}
    wm.resolve_raw("room_a", states, private=frozenset({"binary_sensor.pir"}), public=frozenset({"binary_sensor.door"}))
    wm.update("room_a", True, 0, 180)
    closed = {"binary_sensor.door": "off", "binary_sensor.pir": "off"}
    wm.resolve_raw("room_a", closed, private=frozenset({"binary_sensor.pir"}), public=frozenset({"binary_sensor.door"}))
    wm.update("room_a", False, 0, 180)
    hass.states.get = _states(
        **{"binary_sensor.door": ("off", {}), "binary_sensor.pir": ("off", {"device_class": "motion"})}
    )

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": list(states), "window_close_delay": 180})

    assert info["last_holders"]["sensors"] == ["binary_sensor.door"]
    assert "observed_ago" in info["last_holders"]


def test_entity_states_redact_another_rooms_occupancy_sensor(hass):
    from custom_components.roommind.diagnostics import _build_entity_states

    hass.states.get = MagicMock(return_value=MagicMock(state="on", attributes={}, last_changed=MagicMock()))
    entities = _build_entity_states(
        hass, {"window_sensors": ["input_boolean.someone_home"]}, {"input_boolean.someone_home"}
    )
    assert entities["input_boolean.someone_home"] == {"state": "redacted"}


@pytest.mark.asyncio
async def test_full_export_keeps_a_window_pir_redacted_after_it_loses_its_class(hass, mock_config_entry):
    """Both the window block and the entities section hide a PIR that turned unavailable without a class."""
    from datetime import datetime

    store = MagicMock()
    store.get_settings.return_value = {}
    store.get_rooms.return_value = {"room_a": {"window_sensors": ["binary_sensor.pir"]}}
    coordinator = _make_coordinator()
    wm = coordinator._window_manager
    wm.resolve_raw("room_a", {"binary_sensor.pir": "on"}, private=frozenset({"binary_sensor.pir"}))
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {"binary_sensor.pir": "unavailable"})
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}
    hass.states.get = MagicMock(
        return_value=MagicMock(state="unavailable", attributes={}, last_changed=datetime.now(UTC))
    )

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    room = result["rooms"]["room_a"]
    assert room["entities"]["binary_sensor.pir"] == {"state": "redacted"}
    assert room["window"]["sensors"]["binary_sensor.pir"] == {"redacted": True}


def test_window_block_hides_a_private_holder_removed_from_the_room(hass):
    """Public holder, then private, then removed from window_sensors mid-countdown: never named again."""
    from custom_components.roommind.diagnostics import _build_window_state

    coordinator = _wm_coordinator()
    wm = coordinator._window_manager
    eid = "binary_sensor.contact"
    other = "binary_sensor.other"
    wm.resolve_raw("room_a", {eid: "on", other: "off"}, public=frozenset({eid, other}))
    wm.update("room_a", True, 0, 180)
    wm.resolve_raw("room_a", {eid: "off", other: "off"}, private=frozenset({eid}), public=frozenset({other}))
    wm.update("room_a", False, 0, 180)
    wm.resolve_raw("room_a", {other: "off"}, public=frozenset({other}))  # contact removed from the room
    wm.update("room_a", False, 0, 180)
    hass.states.get = _states(**{eid: ("unavailable", {}), other: ("off", {})})

    info = _build_window_state(hass, coordinator, "room_a", {"window_sensors": [other], "window_close_delay": 180})

    assert info["paused"] is True
    assert info["last_holders"] is None


@pytest.mark.asyncio
async def test_diagnostics_redacts_the_pets_and_the_return(hass, mock_config_entry):
    """When the house is empty, and for how long, never leaves the diagnostics."""
    store = MagicMock()
    store.get_settings.return_value = {
        "pet_comfort_enabled": True,
        "pet_presence_entities": [{"entity_id": "binary_sensor.felix_home", "states": []}],
        "expected_return_entity": "input_datetime.we_are_back",
        "occupancy_state": {"absent_since": 1234567890.0, "absent": True},
    }
    store.get_rooms.return_value = {}
    hass.states.get = MagicMock(return_value=None)
    hass.data[DOMAIN] = {"store": store, "coordinator": _make_coordinator()}
    text = str(await async_get_config_entry_diagnostics(hass, mock_config_entry))
    for secret in ("felix", "we_are_back", "1234567890"):
        assert secret not in text


@pytest.mark.asyncio
async def test_diagnostics_show_the_support_valves(hass, mock_config_entry):
    """The export and the open valves sensor name each support valve with its state."""
    device = {"entity_id": "climate.trv", "type": "trv", "boiler_support_max_temp": 18}
    store = MagicMock()
    store.get_rooms.return_value = {"study": {"area_id": "study", "devices": [device]}}
    store.get_settings.return_value = {"boiler_alert_minutes": 180}
    coordinator = _make_coordinator()
    manager = coordinator._boiler_manager = BoilerManager(hass)
    manager._support_candidates = {"climate.trv": "too_warm"}
    hass.data[DOMAIN] = {"store": store, "coordinator": coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["settings"]["boiler_alert_minutes"] == 180
    coordinator.data = {"boiler_diagnostics": result["boiler"]}
    for shown in (result["boiler"], RoomMindBoilerOpenValvesSensor(coordinator).extra_state_attributes):
        assert shown["support_open"] == []
        assert shown["support_candidates"] == {"climate.trv": "too_warm"}
        assert shown["support_in_seconds"] is None
