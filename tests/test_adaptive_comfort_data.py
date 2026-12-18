"""Adaptive Thermal Comfort in storage, API, entities, history and analytics."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import voluptuous as vol

from custom_components.roommind.sensor import RoomMindAdaptiveComfortSensor, RoomMindTargetTemperatureSensor
from custom_components.roommind.services.analytics_stats import adaptive_comfort_stats, compute_period_stats
from custom_components.roommind.store import _migrate_room
from custom_components.roommind.utils.comfort_insights import calculate_comfort_score
from custom_components.roommind.utils.history_store import COMFORT_FIELDS, HistoryStore
from custom_components.roommind.websocket_api import (
    _ROOM_SAVE_FIELDS,
    _SETTINGS_SAVE_FIELDS,
    websocket_save_room,
    websocket_save_settings,
)

T0 = 1_797_500_000.0
ESTIMATE = {
    "active": True,
    "offset": 0.4,
    "base_heat_target": 20.0,
    "confidence": "medium",
    "operative_estimate": 19.8,
}


def _room(**fields):
    return websocket_save_room._ws_schema({"id": 1, "type": "roommind/rooms/save", "area_id": "x", **fields})


def _settings(**fields):
    return websocket_save_settings._ws_schema({"id": 1, "type": "roommind/settings/save", **fields})


def test_old_rooms_follow_the_global_switch_that_is_off():
    room = _migrate_room({"area_id": "x"})
    assert room["adaptive_comfort_mode"] == "global"
    assert room["adaptive_comfort_max_offset"] is None
    chosen = _migrate_room({"area_id": "x", "adaptive_comfort_mode": "on", "adaptive_comfort_sensitivity": 1.5})
    assert (chosen["adaptive_comfort_mode"], chosen["adaptive_comfort_sensitivity"]) == ("on", 1.5)


@pytest.mark.parametrize(
    ("saved", "now"),
    [(None, []), ("auto", []), ("south", ["south"]), (["west", "east", "west"], ["east", "west"]), (["up"], [])],
)
def test_the_window_directions_become_a_list(saved, now):
    old = {"area_id": "x"} if saved is None else {"area_id": "x", "adaptive_comfort_exposure": saved}
    assert _migrate_room(old)["adaptive_comfort_exposure"] == now


@pytest.mark.asyncio
async def test_a_room_keeps_its_choices_in_the_store(store):
    await store.async_load()
    await store.async_save_room("x", {"adaptive_comfort_mode": "off", "adaptive_comfort_exposure": "south"})
    saved = store.get_rooms()["x"]
    assert (saved["adaptive_comfort_mode"], saved["adaptive_comfort_exposure"]) == ("off", ["south"])
    await store.async_save_room("x", {"adaptive_comfort_exposure": ["west", "east"]})
    assert store.get_rooms()["x"]["adaptive_comfort_exposure"] == ["east", "west"]


@pytest.mark.parametrize(
    ("build", "field", "good", "bad"),
    [
        (_room, "adaptive_comfort_mode", ["global", "on", "off"], ["auto", True]),
        (_room, "adaptive_comfort_sensitivity", [0, 2], [-0.1, 2.1, "nan"]),
        (_room, "adaptive_comfort_max_offset", [None, 0, 1.5], [1.6, -1, "inf"]),
        (_room, "adaptive_comfort_exposure", ["auto", "north_west", [], ["east", "west"]], ["up", ["up"], [None]]),
        (_settings, "adaptive_comfort_max_offset", [0, 1.5], [None, 1.6, "nan"]),
        (_settings, "adaptive_comfort_smoothing_minutes", [5, 240], [4, 241]),
        (_settings, "adaptive_comfort_deadband", [0.1, 0.5], [0, 0.6]),
        (_settings, "adaptive_comfort_rate", [0.1, 3], [0, 4]),
    ],
)
def test_the_api_takes_only_safe_values(build, field, good, bad):
    for value in good:
        assert build(**{field: value})[field] == value
    for value in bad:
        with pytest.raises(vol.Invalid):
            build(**{field: value})


@pytest.mark.parametrize(
    ("command", "fields"), [(websocket_save_room, _ROOM_SAVE_FIELDS), (websocket_save_settings, _SETTINGS_SAVE_FIELDS)]
)
def test_every_accepted_field_is_also_saved(command, fields):
    accepted = {str(key) for key in command._ws_schema.schema if str(key).startswith("adaptive_comfort")}
    assert accepted == {key for key in fields if key.startswith("adaptive_comfort")}
    assert accepted


def _sensors(live):
    coordinator = MagicMock(data={"rooms": {"x": live}})
    return RoomMindTargetTemperatureSensor(coordinator, "x"), RoomMindAdaptiveComfortSensor(coordinator, "x")


def test_the_entities_explain_a_raised_target():
    target, offset = _sensors({"target_temp": 20.4, "adaptive_comfort": ESTIMATE})
    assert target.extra_state_attributes == {"base_heat_target": 20.0, "adaptive_comfort_offset": 0.4}
    assert offset.native_value == 0.4
    assert offset.extra_state_attributes["confidence"] == "medium"
    assert offset.entity_registry_enabled_default is False


@pytest.mark.parametrize("live", [{}, {"adaptive_comfort": None}, {"adaptive_comfort": {**ESTIMATE, "active": False}}])
def test_the_target_sensor_is_unchanged_without_an_offset(live):
    assert _sensors(live)[0].extra_state_attributes is None


def test_the_history_keeps_the_offset_beside_the_effective_target(tmp_path):
    store = HistoryStore(str(tmp_path))
    store.record("a", {"mode": "idle", "heat_target": 20.4, "comfort_offset": 0.4, "cloud_coverage": 100}, timestamp=T0)
    store.record("a", {"mode": "idle", "heat_target": 20.0}, timestamp=T0 + 180)
    first, second = store.read_detail("a")
    assert [float(first[key]) for key in COMFORT_FIELDS] == [0.4, 100]
    assert [second[key] for key in COMFORT_FIELDS] == ["", ""]
    (bucket,) = store._downsample([first], 300)
    assert float(bucket["comfort_offset"]) == 0.4


def _points(**kw):
    return [
        {"ts": T0 + i * 180, "room_temp": 20.0, "mode": "idle", "window_open": False, "outdoor_temp": 10.0, **kw}
        for i in range(21)
    ]


def test_the_figures_keep_judging_the_users_target():
    """The same room at the same temperature scores the same with and without the offset."""
    plain = compute_period_stats(_points(heat_target=20.0, cool_target=None), "auto")
    raised = compute_period_stats(_points(heat_target=20.8, cool_target=None, comfort_offset=0.8), "auto")
    assert raised["comfort"] == plain["comfort"]


def test_what_the_offset_did_in_the_range():
    assert adaptive_comfort_stats(_points(heat_target=20.0)) is None
    idle = adaptive_comfort_stats(_points(heat_target=20.0, comfort_offset=0.0))
    assert (idle["active_hours"], idle["mean_offset"], idle["estimated_extra_heat_pct"]) == (0, None, 0)
    stats = adaptive_comfort_stats(_points(heat_target=20.5, comfort_offset=0.5))
    assert stats["active_hours"] == pytest.approx(1.05, abs=0.06)
    assert stats["mean_offset"] == 0.5
    assert stats["estimated_extra_heat_pct"] == 5.0  # 0.5 K on a 10 K difference


def test_the_score_names_the_offset_and_costs_no_points_for_it():
    room = {"current_temp": 20.4, "heat_target": 20.4, "cool_target": 26.0, "humidity": 45.0}
    room |= {"mold_risk_level": "ok", "humidity_target": None, "window_open": False, "mold_surface_rh": None}
    plain = calculate_comfort_score(**room)
    with_offset = calculate_comfort_score(**room, base_heat_target=20.0, adaptive=ESTIMATE)
    assert with_offset["score"] == plain["score"]
    assert with_offset["adaptive"] == {
        "offset": 0.4,
        "confidence": "medium",
        "operative_estimate": 19.8,
        "base_target_reached": True,
    }
    assert calculate_comfort_score(**room, base_heat_target=20.4, adaptive={**ESTIMATE, "active": False}) == plain
