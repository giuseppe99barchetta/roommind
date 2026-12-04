"""Holds inside full control cycles: no new boiler demand, no learning, no false alarms."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import DOMAIN
from custom_components.roommind.coordinator import ROOM_ENTITY_SUFFIXES, has_indoor_ac
from custom_components.roommind.managers.mold_manager import MoldResult

from .test_device_holds import AC, AREA, OTHER, Home

TRV = "climate.living_trv"
BOILER = "climate.boiler"
TEMP = "sensor.living_room_temp"
OUTDOOR = "sensor.outdoor_temp"
POWER = "sensor.ac_power"


class Cycle(Home):
    """A room with sensors that runs real coordinator cycles (bang-bang, no learned model)."""

    def __init__(self, hass, entry, *, acs=(AC,), trv=True, native=False, orchestrated=True, boiler=True, **settings):
        devices = [{"entity_id": eid, "type": "ac", "role": "auto"} for eid in acs]
        if trv:
            devices.append({"entity_id": TRV, "type": "trv", "role": "auto"})
        room = {
            "acs": list(acs),
            "thermostats": [TRV] if trv else [],
            "devices": devices,
            "schedules": [],
            "humidity_sensor": "",
            "heat_source_orchestration": orchestrated,
            "native_heat_source": native,
        }
        if boiler:
            settings = {
                "boiler_entity": BOILER,
                "boiler_control_type": "climate",
                "hydraulic_bypass_entities": ["climate.bypass"],
                "boiler_min_off_minutes": 0,  # immediate start; the minimum off time has its own tests
                **settings,
            }
        super().__init__(hass, entry, settings=settings, room=room)
        for eid in (AC, OTHER):
            self.states[eid].state = "off"
        self.states[TRV] = self.ac("off")
        self.states[BOILER] = self.ac("off")
        self.states["climate.bypass"] = self.ac("off")
        self.weather(room=20.0, outdoor=10.0)

    def weather(self, *, room, outdoor):
        for eid, value in ((TEMP, room), (OUTDOOR, outdoor)):
            self.states[eid] = SimpleNamespace(state=str(value), attributes={"unit_of_measurement": "°C"})

    async def cycle(self):
        self.calls.clear()
        data = await self.coordinator._async_update_data()
        self.reserved_power = data["reserved_power"]  # Grants end with the cycle
        return data["rooms"][AREA]

    def started(self, entity_id):
        return [
            (service, data)
            for domain, service, data in self.calls
            if domain == "climate" and data.get("entity_id") == entity_id and data.get("hvac_mode") not in (None, "off")
        ]

    @property
    def boiler_demand(self):
        return self.coordinator._boiler_manager.demand_rooms


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_the_setup_heats_with_the_ac_first(hass, mock_config_entry, native):
    home = Cycle(hass, mock_config_entry, native=native)
    await home.cycle()
    assert home.started(AC)
    assert not home.started(TRV)
    assert not home.boiler_demand


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(("room", "outdoor"), [(20.0, 10.0), (15.0, 10.0), (20.0, 1.0), (15.0, -5.0)])
async def test_a_suspension_never_creates_boiler_demand(hass, mock_config_entry, native, room, outdoor):
    home = Cycle(hass, mock_config_entry, native=native)
    await home.cycle()
    await home.suspend()
    home.weather(room=room, outdoor=outdoor)
    for _ in range(3):
        state = await home.cycle()
        assert not home.boiler_demand
        assert not home.started(AC)
        assert not home.started(TRV)
        assert state["commanded_mode"] == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_allowing_the_fallback_does_use_the_boiler(hass, mock_config_entry, native):
    """Control case: the same cold room really would ask for the boiler."""
    home = Cycle(hass, mock_config_entry, native=native)
    await home.cycle()
    await home.suspend(allow_fallback=True)
    home.weather(room=15.0, outdoor=-5.0)
    await home.cycle()
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_an_unknown_source_after_a_restart_means_no_boiler(hass, mock_config_entry, native):
    from .test_device_holds import _saved

    home = Cycle(hass, mock_config_entry, native=native, device_holds=[_saved(heat_source=None)])
    home.weather(room=15.0, outdoor=-5.0)
    with patch("custom_components.roommind.coordinator.time.time", return_value=1_800_000_100.0):
        for _ in range(3):
            await home.cycle()
            assert not home.boiler_demand
            assert not home.started(AC)


@pytest.mark.asyncio
async def test_radiators_that_already_heated_keep_their_demand(hass, mock_config_entry):
    # The boiler can never start here, so the AC is the room's stand-in for the radiators
    home = Cycle(hass, mock_config_entry, boiler_min_demand_rooms=20, boiler_max_wait_minutes=0)
    home.weather(room=20.0, outdoor=1.0)
    state = await home.cycle()
    assert home.boiler_demand == {AREA}
    assert home.started(AC)
    assert state["heat_source_reason"] == "boiler_waiting_ac_fallback"
    # The stand-in is AC demand too: an AC group master runs for it (HS-25)
    modes = home.coordinator._collect_member_room_modes(
        [AC], {AREA: state}, {AREA: home.room}, home.store.get_settings()
    )
    assert modes == ["heating"]
    await home.suspend()
    home.weather(room=20.0, outdoor=10.0)
    for _ in range(2):
        state = await home.cycle()
        assert home.boiler_demand == {AREA}
        assert not home.started(AC)  # not even while waiting for the boiler
        assert state["heat_source_reason"] != "boiler_waiting_ac_fallback"


@pytest.mark.asyncio
async def test_a_lost_room_temperature_cannot_open_the_radiators(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    await home.cycle()
    await home.suspend()
    with patch("custom_components.roommind.coordinator.evaluate_heat_sources", MagicMock(return_value=None)):
        await home.cycle()
    assert not home.boiler_demand
    assert not home.started(TRV)


@pytest.mark.asyncio
async def test_a_second_ac_in_the_room_keeps_heating(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, acs=(AC, OTHER), trv=False, orchestrated=False, boiler=False)
    await home.cycle()
    assert home.started(AC) and home.started(OTHER)
    await home.suspend()
    home.states[OTHER].state = "off"
    home.coordinator._compressor_manager.update_member(OTHER, True)
    state = await home.cycle()
    assert not home.started(AC)
    assert home.started(OTHER)
    assert state["commanded_mode"] == "heating"


@pytest.mark.asyncio
async def test_cooling_is_suspended_and_resumes_only_when_needed(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    home.weather(room=27.0, outdoor=32.0)
    await home.cycle()
    assert home.started(AC)[0][1]["hvac_mode"] == "cool"
    await home.suspend()
    assert (await home.cycle())["commanded_mode"] == "idle"
    assert not home.started(AC)
    await home.resume()
    home.weather(room=22.5, outdoor=32.0)
    await home.cycle()
    assert not home.started(AC)
    home.weather(room=27.0, outdoor=32.0)
    await home.cycle()
    assert home.started(AC)


@pytest.mark.asyncio
async def test_release_with_the_target_reached_stays_off(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    await home.cycle()
    await home.suspend()
    home.weather(room=21.5, outdoor=10.0)
    await home.resume()
    await home.cycle()
    assert not home.started(AC)
    assert home.states[AC].state == "off"


@pytest.mark.asyncio
async def test_release_still_respects_the_minimum_off_time(hass, mock_config_entry):
    from .test_device_holds import GROUP

    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False, compressor_groups=[GROUP])
    await home.cycle()
    assert home.started(AC)
    await home.suspend()
    await home.resume()
    state = await home.cycle()
    assert not home.started(AC)
    assert state["compressor_protection_reason"] == "min_off"
    home.coordinator._compressor_manager._states["g"].compressor_off_since -= 301
    await home.cycle()
    assert home.started(AC)


@pytest.mark.asyncio
@pytest.mark.parametrize(("window", "starts"), [("on", False), ("off", True)])
async def test_release_still_respects_an_open_window(hass, mock_config_entry, window, starts):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    home.room.update({"window_sensors": ["binary_sensor.window"], "window_open_delay": 0})
    home.states["binary_sensor.window"] = SimpleNamespace(state="off", attributes={})
    await home.cycle()
    await home.suspend()
    home.states["binary_sensor.window"].state = window
    await home.resume()
    state = await home.cycle()
    assert state["window_open"] is (window == "on")
    assert bool(home.started(AC)) is starts


BUDGET = {
    "power_budget_enabled": True,
    "power_sensor": "sensor.home",
    "power_sensor_mode": "consumption",
    "power_budget_max_watts": 3300,
}


def _drying(home, strategy):
    if strategy == "mold":
        result = MoldResult("critical", 90.0, prevention_active=True, prevention_strategy="dry")
        return patch.object(home.coordinator._mold_manager, "evaluate", AsyncMock(return_value=result))
    return patch.object(home.coordinator, "_humidity_dry_requested", return_value=True)


def _meter(home, watts):
    home.states["sensor.home"] = SimpleNamespace(state=str(watts), attributes={"unit_of_measurement": "W"})


@pytest.mark.asyncio
@pytest.mark.parametrize("watts", ["3200", "unavailable"])
async def test_release_without_power_stays_off(hass, mock_config_entry, watts):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False, **BUDGET)
    home.room["heat_pump_power_watts"] = 1000
    _meter(home, 500)
    await home.cycle()
    assert home.started(AC)
    await home.suspend()
    await home.resume()
    _meter(home, watts)
    state = await home.cycle()
    assert not home.started(AC)
    assert state["power_budget_blocked"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_a_held_device_reserves_no_power(hass, mock_config_entry, native):
    home = Cycle(hass, mock_config_entry, native=native, **BUDGET)
    home.room["heat_pump_power_watts"] = 1000
    _meter(home, 500)
    await home.suspend()
    state = await home.cycle()
    assert home.reserved_power == 0
    assert state["power_budget_blocked"] is False


@pytest.mark.asyncio
async def test_radiators_need_no_power_for_a_held_ac(hass, mock_config_entry):
    """Without source routing both devices heat: only the radiators are left."""
    home = Cycle(hass, mock_config_entry, orchestrated=False, boiler=False, **BUDGET)
    home.room["heat_pump_power_watts"] = 1000
    _meter(home, 3200)
    await home.cycle()
    await home.suspend()
    state = await home.cycle()
    assert home.states[TRV].state == "heat"
    assert home.reserved_power == 0
    assert state["power_budget_blocked"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["mold", "comfort"])
async def test_drying_reserves_no_power_for_a_held_device(hass, mock_config_entry, strategy):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False, **BUDGET)
    home.room["heat_pump_power_watts"] = 1000
    home.weather(room=23.0, outdoor=10.0)
    _meter(home, 500)
    await home.cycle()
    await home.suspend()
    with _drying(home, strategy):
        await home.cycle()
    assert home.reserved_power == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("physical", ["off", "fan_only", "heat"])
async def test_nothing_is_learned_while_suspended(hass, mock_config_entry, physical):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    home.room["devices"][0]["power_sensor_entity_id"] = POWER
    home.states[POWER] = SimpleNamespace(state="600", attributes={"unit_of_measurement": "W"})
    await home.cycle()
    await home.suspend()
    home.obey = False
    home.states[AC].state = physical
    home.states[AC].attributes["current_temperature"] = 23.0
    coordinator = home.coordinator
    with (
        patch.object(coordinator._ekf_training, "process") as ekf,
        patch.object(coordinator._ekf_training, "clear", wraps=coordinator._ekf_training.clear) as clear,
        patch.object(coordinator._model_inputs, "note") as note,
        patch.object(coordinator, "_step_residual_learner") as residual,
        patch.object(coordinator._head_offsets, "observe") as observe,
    ):
        state = await home.cycle()
    ekf.assert_not_called()
    clear.assert_called_with(AREA)
    note.assert_not_called()
    residual.assert_not_called()
    assert all(call.args[1] is None for call in observe.call_args_list)
    assert state["ac_efficiency_status"] == "normal"


@pytest.mark.asyncio
async def test_learning_continues_without_a_hold(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    with patch.object(home.coordinator._ekf_training, "process") as ekf:
        await home.cycle()
        await home.suspend()
        await home.resume()
        await home.cycle()
    assert ekf.call_count == 2


@pytest.mark.asyncio
async def test_a_suspension_is_not_reported_as_poor_performance(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry, acs=(AC, OTHER), trv=False, orchestrated=False, boiler=False)
    home.weather(room=17.0, outdoor=10.0)
    await home.cycle()
    home.coordinator._mode_on_since[AREA] -= 5 * 3600
    with patch("custom_components.roommind.repairs.async_sync_room_issues"):
        types = {a["type"] for a in (await home.cycle())["anomalies"]}
        assert {"long_run", "target_not_reached"} <= types
        await home.suspend()
        types = {a["type"] for a in (await home.cycle())["anomalies"]}
        assert not {"long_run", "target_not_reached"} & types


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("strategy", ["mold", "comfort"])
async def test_drying_does_not_start_a_held_device(hass, mock_config_entry, strategy, held):
    home = Cycle(hass, mock_config_entry, trv=False, orchestrated=False, boiler=False)
    home.weather(room=23.0, outdoor=10.0)
    await home.cycle()
    if held:
        await home.suspend()
    with _drying(home, strategy):
        await home.cycle()
    assert bool(home.started(AC)) is not held
    if held:
        assert not home.coordinator._mold_dry_original_modes
        assert AREA not in home.coordinator._humidity_dry_started


@pytest.mark.asyncio
async def test_cycles_publish_the_hold_for_diagnostics_and_repairs(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    assert (await home.cycle())["energy_holds"] == {}
    await home.suspend()
    state = await home.cycle()
    assert state["energy_holds"][AC]["stop_state"] == "confirmed"
    assert state["energy_holds"][AC]["holds"][0]["reason"] == "load_shedding"
    assert state["requested_mode"] == "heating"
    assert state["requested_power"] > 0
    await home.resume()
    assert home.coordinator.room_hold_status(AREA) == {}


@pytest.mark.asyncio
async def test_holds_update_the_entities_without_waiting_for_a_cycle(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    with patch.object(home.coordinator, "async_update_listeners") as update:
        await home.suspend()
        assert update.call_count == 1
        await home.resume()
        assert update.call_count == 2


@pytest.mark.parametrize(
    ("room", "expected"),
    [
        ({"devices": [{"entity_id": AC, "type": "ac"}]}, True),
        ({"devices": [{"entity_id": TRV, "type": "trv"}]}, False),
        ({"devices": [{"entity_id": AC, "type": "ac"}], "is_outdoor": True}, False),
        ({}, False),
    ],
)
def test_the_suspension_entity_belongs_to_indoor_rooms_with_an_ac(room, expected):
    assert "_energy_suspended" in ROOM_ENTITY_SUFFIXES
    assert has_indoor_ac(room) is expected


@pytest.mark.asyncio
async def test_a_new_ac_room_gets_its_entity_once_and_forgets_it_when_removed(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    coordinator = home.coordinator
    coordinator.async_add_binary_sensor_entities = MagicMock()
    registry = MagicMock()
    registry.async_get.return_value = None
    with (
        patch("custom_components.roommind.binary_sensor._get_room_display_name", return_value="Room"),
        patch("homeassistant.helpers.entity_registry.async_get", return_value=registry),
    ):
        await coordinator.async_room_added(home.room)
        await coordinator.async_room_added(home.room)
    added = [type(e).__name__ for c in coordinator.async_add_binary_sensor_entities.call_args_list for e in c.args[0]]
    assert added.count("RoomMindEnergySuspendedSensor") == 1
    assert AREA in coordinator._energy_hold_entity_areas
    registry.entities.values.return_value = []
    with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
        await coordinator.async_room_removed(AREA)
    assert AREA not in coordinator._energy_hold_entity_areas


def test_cleanup_keeps_the_suspension_entity_only_for_indoor_ac_rooms(hass, mock_config_entry):
    home = Cycle(hass, mock_config_entry)
    ac = {"devices": [{"entity_id": AC, "type": "ac"}]}
    store = MagicMock()
    store.get_rooms.return_value = {"bed": ac, "hall": {}, "garden": {**ac, "is_outdoor": True}}
    hass.data[DOMAIN]["store"] = store
    registry = MagicMock()
    registry.entities.values.return_value = [
        MagicMock(
            platform=DOMAIN,
            unique_id=f"{DOMAIN}_{area}_energy_suspended",
            entity_id=f"binary_sensor.roommind_{area}_energy_suspended",
        )
        for area in ("bed", "hall", "garden")
    ]
    with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
        home.coordinator.cleanup_orphaned_entities()
    removed = [c.args[0] for c in registry.async_remove.call_args_list]
    assert removed == [f"binary_sensor.roommind_{area}_energy_suspended" for area in ("hall", "garden")]


@pytest.mark.asyncio
async def test_a_stand_in_denied_power_wakes_no_ac_group_master(hass, mock_config_entry):
    """Only a stand-in head that really runs counts for its group master (HS25-01)."""
    home = Cycle(hass, mock_config_entry, boiler_min_demand_rooms=20, boiler_max_wait_minutes=0, **BUDGET)
    home.room["heat_pump_power_watts"] = 1000
    _meter(home, 3200)  # 100 W left
    home.weather(room=20.0, outdoor=1.0)
    state = await home.cycle()
    assert home.boiler_demand == {AREA}
    assert not home.started(AC)
    modes = home.coordinator._collect_member_room_modes(
        [AC], {AREA: state}, {AREA: home.room}, home.store.get_settings()
    )
    assert "heating" not in modes
