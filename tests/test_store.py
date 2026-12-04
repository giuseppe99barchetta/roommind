"""Tests for RoomMind room store."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.const import DEFAULT_COMFORT_HEAT, DEFAULT_ECO_HEAT


@pytest.mark.asyncio
async def test_save_room_creates_new(store):
    """Saving a room with a new area_id creates it with defaults."""
    await store.async_load()

    room = await store.async_save_room("wohnzimmer", {})

    assert room["area_id"] == "wohnzimmer"
    assert room["thermostats"] == []
    assert room["acs"] == []
    assert room["temperature_sensor"] == ""
    assert room["humidity_sensor"] == ""
    assert room["climate_mode"] == "auto"
    assert room["schedules"] == []
    assert room["schedule_selector_entity"] == ""
    assert room["comfort_heat"] == DEFAULT_COMFORT_HEAT
    assert room["eco_heat"] == DEFAULT_ECO_HEAT
    assert "comfort_temp" not in room
    assert "eco_temp" not in room
    assert room["climate_control_enabled"] is True


@pytest.mark.asyncio
async def test_save_room_updates_existing(store):
    """Saving a room twice updates the existing room."""
    await store.async_load()

    await store.async_save_room("wohnzimmer", {"thermostats": ["climate.wz_trv"]})
    updated = await store.async_save_room("wohnzimmer", {"thermostats": ["climate.wz_trv", "climate.wz_trv2"]})

    assert updated["area_id"] == "wohnzimmer"
    assert updated["thermostats"] == ["climate.wz_trv", "climate.wz_trv2"]


@pytest.mark.asyncio
async def test_save_room_with_all_fields(store):
    """Saving a room with all fields stores them correctly."""
    await store.async_load()

    room = await store.async_save_room(
        "schlafzimmer",
        {
            "thermostats": ["climate.sz_trv"],
            "acs": ["climate.sz_ac"],
            "devices": [
                {"entity_id": "climate.sz_trv", "type": "trv", "role": "auto", "heating_system_type": ""},
                {"entity_id": "climate.sz_ac", "type": "ac", "role": "auto", "heating_system_type": ""},
            ],
            "temperature_sensor": "sensor.sz_temp",
            "humidity_sensor": "sensor.sz_humidity",
            "climate_mode": "heat_only",
            "schedules": [{"entity_id": "schedule.bedroom_heating"}],
            "schedule_selector_entity": "",
            "comfort_heat": 22.0,
            "eco_heat": 18.0,
        },
    )

    assert room["area_id"] == "schlafzimmer"
    assert room["thermostats"] == ["climate.sz_trv"]
    assert room["acs"] == ["climate.sz_ac"]
    assert room["temperature_sensor"] == "sensor.sz_temp"
    assert room["humidity_sensor"] == "sensor.sz_humidity"
    assert room["climate_mode"] == "heat_only"
    assert room["schedules"] == [{"entity_id": "schedule.bedroom_heating"}]
    assert room["schedule_selector_entity"] == ""
    assert room["comfort_heat"] == 22.0
    assert room["eco_heat"] == 18.0


@pytest.mark.asyncio
async def test_get_rooms(store):
    """After saving a room it appears in get_rooms()."""
    await store.async_load()

    await store.async_save_room("wohnzimmer", {"thermostats": ["climate.wz_trv"]})

    rooms = store.get_rooms()
    assert "wohnzimmer" in rooms
    assert rooms["wohnzimmer"]["thermostats"] == ["climate.wz_trv"]


@pytest.mark.asyncio
async def test_get_room(store):
    """get_room returns the correct room or None."""
    await store.async_load()

    await store.async_save_room("kueche", {"temperature_sensor": "sensor.kueche_temp"})

    result = store.get_room("kueche")
    assert result is not None
    assert result["area_id"] == "kueche"
    assert result["temperature_sensor"] == "sensor.kueche_temp"

    assert store.get_room("nonexistent_id") is None


@pytest.mark.asyncio
async def test_delete_room(store):
    """Deleting a room removes it from the store."""
    await store.async_load()

    await store.async_save_room("badezimmer", {})
    await store.async_delete_room("badezimmer")

    assert store.get_rooms() == {}


@pytest.mark.asyncio
async def test_delete_nonexistent_raises(store):
    """Deleting a room that doesn't exist raises KeyError."""
    await store.async_load()

    with pytest.raises(KeyError):
        await store.async_delete_room("nonexistent_id")


@pytest.mark.asyncio
async def test_load_restores_data(store):
    """Loading from store restores room data correctly."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "thermostats": ["climate.wz_trv"],
                "acs": [],
                "devices": [{"entity_id": "climate.wz_trv", "type": "trv", "role": "auto", "heating_system_type": ""}],
                "temperature_sensor": "sensor.wz_temp",
                "climate_mode": "auto",
                "schedules": [{"entity_id": "schedule.wz_heating"}],
                "schedule_selector_entity": "",
                "comfort_temp": 21.0,
                "eco_temp": 17.0,
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)

    await store.async_load()

    rooms = store.get_rooms()
    assert "wohnzimmer" in rooms
    assert rooms["wohnzimmer"]["thermostats"] == ["climate.wz_trv"]
    assert rooms["wohnzimmer"]["schedules"] == [{"entity_id": "schedule.wz_heating"}]
    assert rooms["wohnzimmer"]["schedule_selector_entity"] == ""
    assert rooms["wohnzimmer"]["comfort_heat"] == 21.0
    assert rooms["wohnzimmer"]["eco_heat"] == 17.0


@pytest.mark.asyncio
async def test_get_rooms_returns_copy(store):
    """get_rooms returns a copy, not the internal dict."""
    await store.async_load()

    await store.async_save_room("wohnzimmer", {})

    rooms = store.get_rooms()
    rooms.clear()
    assert store.get_rooms() != {}


@pytest.mark.asyncio
async def test_save_room_with_multiple_schedules(store):
    """Saving a room with multiple schedules stores them correctly."""
    await store.async_load()

    room = await store.async_save_room(
        "wohnzimmer",
        {
            "schedules": [
                {"entity_id": "schedule.morning"},
                {"entity_id": "schedule.evening"},
            ],
            "schedule_selector_entity": "input_boolean.schedule_toggle",
        },
    )

    assert room["schedules"] == [
        {"entity_id": "schedule.morning"},
        {"entity_id": "schedule.evening"},
    ]
    assert room["schedule_selector_entity"] == "input_boolean.schedule_toggle"


@pytest.mark.asyncio
async def test_get_settings_default_empty(store):
    """Fresh store returns empty settings dict."""
    await store.async_load()
    assert store.get_settings() == {}


@pytest.mark.asyncio
async def test_save_settings_persists(store):
    """Saving settings merges and persists."""
    await store.async_load()
    result = await store.async_save_settings({"outdoor_temp_sensor": "sensor.outdoor"})
    assert result["outdoor_temp_sensor"] == "sensor.outdoor"
    saved_data = store._store.async_save.call_args[0][0]
    assert saved_data["settings"]["outdoor_temp_sensor"] == "sensor.outdoor"
    assert "rooms" in saved_data


@pytest.mark.asyncio
async def test_settings_migration_from_old_store(store):
    """Stores without 'settings' key get an empty dict."""
    store._store.async_load = AsyncMock(return_value={"rooms": {"r1": {"area_id": "r1", "schedules": []}}})
    await store.async_load()
    assert store.get_settings() == {}


@pytest.mark.asyncio
async def test_orphan_settings_removed_on_load(store):
    """Legacy heating_threshold/cooling_threshold are stripped and persisted."""
    store._store.async_load = AsyncMock(
        return_value={
            "rooms": {},
            "settings": {
                "outdoor_temp_sensor": "sensor.outdoor",
                "heating_threshold": 0.3,
                "cooling_threshold": 1,
            },
        }
    )
    await store.async_load()

    settings = store.get_settings()
    assert "heating_threshold" not in settings
    assert "cooling_threshold" not in settings
    assert settings["outdoor_temp_sensor"] == "sensor.outdoor"
    saved_data = store._store.async_save.call_args[0][0]
    assert "heating_threshold" not in saved_data["settings"]
    assert "cooling_threshold" not in saved_data["settings"]


@pytest.mark.asyncio
async def test_orphan_settings_load_without_them_no_save(store):
    """Clean settings don't trigger a migration save."""
    store._store.async_load = AsyncMock(
        return_value={"rooms": {}, "settings": {"outdoor_temp_sensor": "sensor.outdoor"}}
    )
    await store.async_load()
    assert not store._store.async_save.called


@pytest.mark.asyncio
async def test_thermal_data_persistence(store):
    """Thermal data can be saved and retrieved."""
    await store.async_load()
    data = {"room1": {"heating_rate": 0.5, "cooling_rate": -0.3}}
    await store.async_save_thermal_data(data)
    result = store.get_thermal_data()
    assert result == data


@pytest.mark.asyncio
async def test_thermal_data_migration_from_old_store(store):
    """Old store without thermal_data key loads cleanly."""
    store._store.async_load = AsyncMock(return_value={"rooms": {"r1": {"area_id": "r1", "schedules": []}}})
    await store.async_load()
    # After fresh load, thermal data should be empty dict
    assert store.get_thermal_data() == {}


# ---------------------------------------------------------------------------
# Split heat/cool temperature migration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_migrate_room_temps_adds_split_fields(store):
    """Room with only comfort_temp/eco_temp gets split fields on read."""
    from custom_components.roommind.const import DEFAULT_COMFORT_COOL, DEFAULT_ECO_COOL

    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "comfort_temp": 22.0,
                "eco_temp": 18.0,
                "thermostats": [],
                "acs": [],
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    room = store.get_room("wohnzimmer")
    assert room is not None
    assert room["comfort_heat"] == 22.0
    assert room["comfort_cool"] == DEFAULT_COMFORT_COOL  # 24.0
    assert room["eco_heat"] == 18.0
    assert room["eco_cool"] == DEFAULT_ECO_COOL  # 27.0


@pytest.mark.asyncio
async def test_migrate_room_temps_preserves_existing(store):
    """Room that already has split fields is not overwritten by migration."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "comfort_temp": 22.0,
                "eco_temp": 18.0,
                "comfort_heat": 20.0,
                "comfort_cool": 25.0,
                "eco_heat": 16.0,
                "eco_cool": 28.0,
                "thermostats": [],
                "acs": [],
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    room = store.get_room("wohnzimmer")
    assert room is not None
    # Migration must NOT overwrite existing split fields
    assert room["comfort_heat"] == 20.0
    assert room["comfort_cool"] == 25.0
    assert room["eco_heat"] == 16.0
    assert room["eco_cool"] == 28.0


@pytest.mark.asyncio
async def test_update_room_missing_raises_key_error(store):
    """async_update_room on a non-existent room should raise KeyError."""
    await store.async_load()
    with pytest.raises(KeyError):
        await store.async_update_room("nonexistent", {"comfort_temp": 21.0})


@pytest.mark.asyncio
async def test_is_outdoor_default(store):
    """Saving without is_outdoor defaults to False; explicit True persists."""
    await store.async_load()

    room = await store.async_save_room("terrasse", {})
    assert room["is_outdoor"] is False

    outdoor = await store.async_save_room("balkon", {"is_outdoor": True})
    assert outdoor["is_outdoor"] is True


@pytest.mark.asyncio
async def test_save_room_defaults_valve_protection_exclude(store):
    """Saving a room without valve_protection_exclude defaults to empty list."""
    await store.async_load()

    room = await store.async_save_room("wohnzimmer", {"thermostats": ["climate.wz_trv"]})

    assert room["valve_protection_exclude"] == []


@pytest.mark.asyncio
async def test_save_room_defaults_heat_source_orchestration(store):
    """Saving a room without heat source fields defaults correctly."""
    await store.async_load()

    room = await store.async_save_room("wohnzimmer", {})

    assert room["heat_source_orchestration"] is False
    assert room["heat_source_primary_delta"] == 1.5
    assert room["heat_source_outdoor_threshold"] == 5.0
    assert room["heat_source_ac_min_outdoor"] == -15.0
    assert (room["capacity_priority"], room["capacity_priority_entity"]) == ("normal", "")


@pytest.mark.asyncio
async def test_save_room_heat_source_explicit_values(store):
    """Saving with explicit heat source config stores them correctly."""
    await store.async_load()

    room = await store.async_save_room(
        "wohnzimmer",
        {
            "heat_source_orchestration": True,
            "heat_source_primary_delta": 2.0,
            "heat_source_outdoor_threshold": 8.0,
            "heat_source_ac_min_outdoor": -10.0,
        },
    )

    assert room["heat_source_orchestration"] is True
    assert room["heat_source_primary_delta"] == 2.0
    assert room["heat_source_outdoor_threshold"] == 8.0
    assert room["heat_source_ac_min_outdoor"] == -10.0


@pytest.mark.asyncio
async def test_save_room_heat_source_update_merges(store):
    """Updating an existing room with heat source fields merges them."""
    await store.async_load()
    await store.async_save_room("wohnzimmer", {})
    updated = await store.async_save_room("wohnzimmer", {"heat_source_orchestration": True})
    assert updated["heat_source_orchestration"] is True
    # Other heat source defaults should remain from creation
    assert updated["heat_source_primary_delta"] == 1.5


# ---------------------------------------------------------------------------
# Unified Device Model migration and sync
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_migration_legacy_room_gets_devices(store):
    """Room loaded without 'devices' key gets it via migration."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "thermostats": ["climate.trv1", "climate.trv2"],
                "acs": ["climate.ac1"],
                "heating_system_type": "radiator",
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    # Migration should have persisted
    store._store.async_save.assert_called_once()
    saved = store._store.async_save.call_args.args[0]["rooms"]["wohnzimmer"]
    assert [d["entity_id"] for d in saved["devices"]] == ["climate.trv1", "climate.trv2", "climate.ac1"]

    room = store.get_room("wohnzimmer")
    assert "devices" in room
    assert len(room["devices"]) == 3
    # TRVs get the room-level heating_system_type
    assert room["devices"][0] == {
        "entity_id": "climate.trv1",
        "type": "trv",
        "role": "auto",
        "heating_system_type": "radiator",
        "idle_action": "off",
        "idle_fan_mode": "low",
        "setpoint_mode": "proportional",
    }
    assert room["devices"][2] == {
        "entity_id": "climate.ac1",
        "type": "ac",
        "role": "auto",
        "heating_system_type": "",
        "idle_action": "off",
        "idle_fan_mode": "low",
        "setpoint_mode": "proportional",
    }
    # Legacy keys are consistent
    assert room["thermostats"] == ["climate.trv1", "climate.trv2"]
    assert room["acs"] == ["climate.ac1"]


@pytest.mark.asyncio
async def test_migration_room_with_devices_not_saved(store):
    """Room already having 'devices' key does not trigger migration save."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "thermostats": ["climate.trv1"],
                "acs": [],
                "devices": [{"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": ""}],
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    # No migration save needed
    assert not store._store.async_save.called


@pytest.mark.asyncio
async def test_save_room_with_devices_syncs_legacy(store):
    """Saving with 'devices' regenerates thermostats/acs from devices."""
    await store.async_load()
    room = await store.async_save_room(
        "wohnzimmer",
        {
            "devices": [
                {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": "underfloor"},
                {"entity_id": "climate.ac1", "type": "ac", "role": "auto", "heating_system_type": ""},
            ],
        },
    )
    assert room["thermostats"] == ["climate.trv1"]
    assert room["acs"] == ["climate.ac1"]
    assert room["heating_system_type"] == "underfloor"


@pytest.mark.asyncio
async def test_save_room_with_legacy_syncs_devices(store):
    """Saving with thermostats/acs (no devices) regenerates devices."""
    await store.async_load()
    room = await store.async_save_room(
        "wohnzimmer",
        {
            "thermostats": ["climate.trv1"],
            "acs": ["climate.ac1"],
            "heating_system_type": "radiator",
        },
    )
    assert "devices" in room
    assert len(room["devices"]) == 2
    assert room["devices"][0]["entity_id"] == "climate.trv1"
    assert room["devices"][0]["type"] == "trv"
    assert room["devices"][0]["heating_system_type"] == "radiator"
    assert room["devices"][1]["entity_id"] == "climate.ac1"
    assert room["devices"][1]["type"] == "ac"
    assert room["devices"][1]["heating_system_type"] == ""


@pytest.mark.asyncio
async def test_update_existing_with_devices_syncs_legacy(store):
    """Updating an existing room with 'devices' regenerates legacy keys."""
    await store.async_load()
    await store.async_save_room("wohnzimmer", {"thermostats": ["climate.trv1"]})
    updated = await store.async_save_room(
        "wohnzimmer",
        {
            "devices": [
                {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": ""},
                {"entity_id": "climate.trv2", "type": "trv", "role": "auto", "heating_system_type": ""},
            ],
        },
    )
    assert updated["thermostats"] == ["climate.trv1", "climate.trv2"]
    assert updated["acs"] == []


@pytest.mark.asyncio
async def test_update_existing_with_legacy_syncs_devices(store):
    """Updating an existing room with thermostats (no devices) regenerates devices."""
    await store.async_load()
    # Create room with devices
    await store.async_save_room(
        "wohnzimmer",
        {
            "devices": [{"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": ""}],
        },
    )
    # Update with legacy format (old frontend) — no devices key
    updated = await store.async_save_room(
        "wohnzimmer",
        {
            "thermostats": ["climate.trv1", "climate.trv2"],
            "acs": ["climate.ac1"],
        },
    )
    assert len(updated["devices"]) == 3
    assert updated["devices"][0]["entity_id"] == "climate.trv1"
    assert updated["devices"][0]["type"] == "trv"
    assert updated["devices"][1]["entity_id"] == "climate.trv2"
    assert updated["devices"][1]["type"] == "trv"
    assert updated["devices"][2]["entity_id"] == "climate.ac1"
    assert updated["devices"][2]["type"] == "ac"


@pytest.mark.asyncio
async def test_migration_heat_pump_to_ac(store):
    """Rooms with heat_pump devices get migrated to ac on load."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "thermostats": ["climate.trv1"],
                "acs": ["climate.hp1"],
                "devices": [
                    {"entity_id": "climate.trv1", "type": "trv", "role": "auto", "heating_system_type": ""},
                    {"entity_id": "climate.hp1", "type": "heat_pump", "role": "auto", "heating_system_type": ""},
                ],
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    # Migration should have persisted
    store._store.async_save.assert_called_once()
    saved = store._store.async_save.call_args.args[0]["rooms"]["wohnzimmer"]
    assert saved["devices"][1]["type"] == "ac"
    assert saved["acs"] == ["climate.hp1"]

    room = store.get_room("wohnzimmer")
    # heat_pump should be migrated to ac
    assert room["devices"][1]["type"] == "ac"
    assert room["acs"] == ["climate.hp1"]


def test_migrate_override_auto_creates_dead_band():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "auto", "comfort_cool": 24.0, "override_temp": 21.0}
    _migrate_override_fields(room)
    assert "override_temp" not in room
    assert room["override_heat"] == 21.0
    assert room["override_cool"] == 24.0


def test_migrate_override_auto_legacy_above_comfort_cool():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "auto", "comfort_cool": 24.0, "override_temp": 26.0}
    _migrate_override_fields(room)
    assert room["override_heat"] == 26.0
    assert room["override_cool"] == 26.0


def test_migrate_override_heat_only():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "heat_only", "override_temp": 22.0}
    _migrate_override_fields(room)
    assert room["override_heat"] == 22.0
    assert room["override_cool"] is None


def test_migrate_override_cool_only():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "cool_only", "override_temp": 22.0}
    _migrate_override_fields(room)
    assert room["override_heat"] is None
    assert room["override_cool"] == 22.0


def test_migrate_override_none_value_dropped():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "auto", "override_temp": None}
    _migrate_override_fields(room)
    assert "override_temp" not in room
    assert "override_heat" not in room
    assert "override_cool" not in room


def test_migrate_override_no_legacy_is_noop():
    from custom_components.roommind.store import _migrate_override_fields

    room = {"climate_mode": "auto", "override_heat": 19.0, "override_cool": 26.0}
    _migrate_override_fields(room)
    assert room["override_heat"] == 19.0
    assert room["override_cool"] == 26.0
    assert "override_temp" not in room


@pytest.mark.asyncio
async def test_migration_override_temp_on_load(store):
    """Rooms with legacy override_temp get migrated and persisted on load."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "climate_mode": "auto",
                "comfort_cool": 24.0,
                "override_temp": 21.0,
                "override_type": "custom",
                "override_until": None,
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    store._store.async_save.assert_called_once()
    saved = store._store.async_save.call_args.args[0]["rooms"]["wohnzimmer"]
    assert "override_temp" not in saved
    assert saved["override_heat"] == 21.0
    assert saved["override_cool"] == 24.0

    room = store.get_room("wohnzimmer")
    assert "override_temp" not in room
    assert room["override_heat"] == 21.0
    assert room["override_cool"] == 24.0


@pytest.mark.asyncio
async def test_new_rooms_get_safe_night_and_smart_ventilation_defaults(store):
    room = await store.async_save_room("bedroom", {})

    assert room["night_mode_enabled"] is False
    assert room["night_start"] == "22:00"
    assert room["night_end"] == "07:00"
    assert room["night_ramp_minutes"] == 60
    assert room["smart_ventilation_enabled"] is False
    assert room["smart_ventilation_minutes"] == 15


@pytest.mark.asyncio
async def test_new_rooms_get_comfort_feature_defaults(store):
    """New rooms expose opt-in comfort automation safely."""
    room = await store.async_save_room("room_comfort", {})

    assert room["window_smart_recovery_enabled"] is False
    assert room["preconditioning_enabled"] is True
    assert room["humidity_comfort_enabled"] is False
    assert room["active_profile"] == ""
    assert room["anomaly_detection_enabled"] is True


@pytest.mark.asyncio
async def test_legacy_auto_mode_migrates_to_automatic_control(store):
    """Old "auto" pinned the room with a permanent custom override; it is now None."""
    stored_data = {
        "rooms": {
            "sala": {
                "area_id": "sala",
                "thermostats": [],
                "acs": [],
                "schedules": [],
                "room_hvac_mode": "auto",
                "override_heat": 21.0,
                "override_cool": 24.0,
                "override_until": None,
                "override_type": "custom",
                "room_last_hvac_mode": "dry",
            },
            "studio": {
                "area_id": "studio",
                "thermostats": [],
                "acs": [],
                "schedules": [],
                "room_hvac_mode": "off",
                "override_heat": 22.0,
                "override_cool": None,
                "override_until": 9999999999.0,
                "override_type": "boost",
                "room_last_hvac_mode": "heat",
            },
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    sala = store.get_room("sala")
    assert sala["room_hvac_mode"] is None
    assert sala["override_heat"] is None and sala["override_type"] is None
    assert sala["room_last_hvac_mode"] is None

    studio = store.get_room("studio")
    assert studio["room_hvac_mode"] == "off"  # deliberate OFF is kept
    assert studio["override_heat"] == 22.0  # timed overrides are untouched
    assert studio["room_last_hvac_mode"] == "heat"


@pytest.mark.asyncio
async def test_migration_persists_legacy_temps_as_split_fields(store):
    """Legacy comfort_temp/eco_temp end up as comfort_heat/eco_heat in the saved payload (D1, T6)."""
    stored_data = {
        "rooms": {
            "wohnzimmer": {
                "area_id": "wohnzimmer",
                "comfort_temp": 22.0,
                "eco_temp": 16.0,
                "override_temp": None,
                "schedules": [],
            }
        }
    }
    store._store.async_load = AsyncMock(return_value=stored_data)
    await store.async_load()

    store._store.async_save.assert_called_once()
    saved = store._store.async_save.call_args.args[0]["rooms"]["wohnzimmer"]
    assert saved["comfort_heat"] == 22.0
    assert saved["eco_heat"] == 16.0
    assert saved["comfort_cool"] == 24.0
    assert saved["eco_cool"] == 27.0


@pytest.mark.asyncio
async def test_dehumidifier_learning_persists_with_the_store(store):
    await store.async_load()
    data = {"switch.dryer": {"k": [0.2, 0.3, 0.5], "k_n": [1, 2, 3]}}
    store.set_dehumidifier_data(data)
    await store.async_save_thermal_data({})
    assert store._store.async_save.call_args.args[0]["dehumidifier_data"] == data
    assert store.get_dehumidifier_data() == data


@pytest.mark.asyncio
async def test_save_room_heat_source_strategy_defaults(store):
    """Rooms without a strategy keep today's automatic routing; fallbacks have safe defaults."""
    await store.async_load()
    room = await store.async_save_room("camera", {})
    assert room["heat_source_strategy"] == "auto"
    assert (room["heat_source_fallback_unavailable"], room["heat_source_fallback_outdoor"]) == (True, True)
    assert (room["heat_source_fallback_power"], room["heat_source_fallback_deficit"]) == (False, False)
    room = await store.async_save_room(
        "camera", {"heat_source_strategy": "prefer_ac", "heat_source_fallback_deficit": True}
    )
    assert room["heat_source_strategy"] == "prefer_ac"
    assert room["heat_source_fallback_deficit"] is True


@pytest.mark.asyncio
async def test_a_room_stored_before_the_source_strategy_loads_as_automatic(store):
    """A room saved by an older version (no strategy, fallbacks or capacity priority) keeps today's behaviour."""
    from custom_components.roommind.utils.heat_source_strategy import AUTO, configured, policy

    devices = [
        {"entity_id": "climate.trv", "type": "trv", "role": "auto", "heating_system_type": "radiator"},
        {"entity_id": "climate.ac", "type": "ac", "role": "auto", "heating_system_type": ""},
    ]
    old_room = {
        "area_id": "camera",
        "devices": devices,
        "temperature_sensor": "sensor.t",
        "heat_source_orchestration": True,
    }
    store._store.async_load = AsyncMock(return_value={"rooms": {"camera": old_room}})
    await store.async_load()
    room = store.get_rooms()["camera"]
    assert configured(room) == "auto"
    assert policy(room) is AUTO
    assert room.get("capacity_priority", "normal") == "normal"


@pytest.mark.asyncio
async def test_create_room_keeps_fan_only_window_choice(store):
    """A new room kept its fan on with the window open even when created with False (audit item 16)."""
    await store.async_load()

    off = await store.async_save_room("studio", {"keep_fan_only_on_window_open": False})
    assert off["keep_fan_only_on_window_open"] is False
    default = await store.async_save_room("sala", {})
    assert default["keep_fan_only_on_window_open"] is True
    updated = await store.async_save_room("sala", {"keep_fan_only_on_window_open": False})
    assert updated["keep_fan_only_on_window_open"] is False
