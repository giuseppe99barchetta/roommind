"""Start reservations, recovery turns and priority in real control cycles."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.climate import RoomMindClimate
from custom_components.roommind.coordinator import _coordination_priority
from custom_components.roommind.managers.energy_manager import EnergyManager
from custom_components.roommind.managers.power_budget_manager import read_loads
from custom_components.roommind.sensor import RoomMindComfortScoreSensor
from custom_components.roommind.services.control_preview import build_control_preview
from custom_components.roommind.utils.climate_commands import activated_since, async_climate_call

from .test_device_holds import AC, AREA, OTHER
from .test_device_holds_cycle import BUDGET, Cycle

STUDIO = "studio"
STUDIO_TEMP = "sensor.studio_temp"


class TwoRooms(Cycle):
    """Two cold rooms with one AC each. Together they need more than the house has."""

    def __init__(self, hass, entry, *, watts=2000, obey=True, studio=18.0, **settings):
        super().__init__(hass, entry, trv=False, orchestrated=False, boiler=False, **{**BUDGET, **settings})
        self.obey = obey
        self.coordinator._compressor_manager.load_groups([])
        self.room["heat_pump_power_watts"] = watts
        self.studio = {
            **self.room,
            "area_id": STUDIO,
            "acs": [OTHER],
            "devices": [{"entity_id": OTHER, "type": "ac", "role": "auto"}],
            "temperature_sensor": STUDIO_TEMP,
        }
        self.rooms = {AREA: self.room, STUDIO: self.studio}
        self.store.get_rooms.return_value = self.rooms
        self.store.get_room.side_effect = self.rooms.get
        self.states[STUDIO_TEMP] = SimpleNamespace(state=str(studio), attributes={"unit_of_measurement": "°C"})
        self.meter(500)

    def meter(self, watts, *, age=0):
        self.states["sensor.home"] = SimpleNamespace(
            state=str(watts),
            attributes={"unit_of_measurement": "W"},
            last_reported=datetime.now(UTC) - timedelta(seconds=age),
            last_changed=datetime.now(UTC) - timedelta(seconds=age),
        )

    async def cycle(self):
        self.calls.clear()
        return await self.coordinator._async_update_data()

    def entity(self, area_id):
        entity = RoomMindClimate(self.coordinator, area_id)
        entity.hass = self.hass
        return entity


@pytest.mark.asyncio
@pytest.mark.parametrize("obey", [True, False])
async def test_the_second_room_waits_while_the_meter_lags(hass, mock_config_entry, obey):
    home = TwoRooms(hass, mock_config_entry, obey=obey)
    await home.cycle()
    started = [eid for eid in (AC, OTHER) if home.started(eid)]
    assert len(started) == 1
    for _ in range(3):
        home.meter(500)  # Fresh, but the first AC does not show yet
        data = await home.cycle()
        assert not home.started(({AC, OTHER} - set(started)).pop())
        assert data["reserved_power"] == 2000
    waiting = AREA if started == [OTHER] else STUDIO
    assert data["rooms"][waiting]["power_budget_reason"] == "insufficient_power"
    assert data["rooms"][waiting]["power_budget_waiting_since"] <= time.time()
    home.coordinator.data = data
    sensor = RoomMindComfortScoreSensor(home.coordinator, waiting)
    assert sensor.extra_state_attributes["power_budget_reason"] == "insufficient_power"


@pytest.mark.asyncio
async def test_rooms_that_fit_still_start_in_the_same_cycle(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry, watts=1000)
    data = await home.cycle()
    assert home.started(AC) and home.started(OTHER)
    assert data["rooms"][AREA]["power_budget_reason"] is None
    assert data["rooms"][AREA]["power_budget_waiting_since"] is None


@pytest.mark.asyncio
async def test_after_a_hold_rooms_start_one_at_a_time(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry, watts=500)
    await home.suspend()
    home.states[OTHER].state = "off"
    await home.cycle()
    assert home.started(OTHER)
    await home.resume()
    data = await home.cycle()
    assert not home.started(AC)
    assert data["rooms"][AREA]["power_budget_reason"] == "start_in_progress"
    home.meter(500)  # Published again, but not a new value
    await home.cycle()
    assert not home.started(AC)
    home.meter(501)
    await home.cycle()
    assert home.started(AC)


@pytest.mark.asyncio
async def test_the_recovery_period_starts_with_a_hold_and_ends(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    coordinator = home.coordinator
    assert not coordinator.starts_one_at_a_time()
    await home.suspend()
    await home.resume()  # No cycle in between
    assert coordinator.starts_one_at_a_time()
    with patch("custom_components.roommind.coordinator.time.monotonic", return_value=time.monotonic() + 601):
        assert not coordinator.starts_one_at_a_time()


@pytest.mark.asyncio
async def test_a_sent_start_counts_even_if_the_room_then_fails(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    process = home.coordinator._async_process_room

    async def fail_after_commands(*args, **kwargs):
        await process(*args, **kwargs)
        raise RuntimeError("late failure")

    with patch.object(home.coordinator, "_async_process_room", fail_after_commands):
        await home.cycle()
    data = await home.cycle()
    assert data["reserved_power"] == 2000


@pytest.mark.asyncio
async def test_unstarted_grants_end_with_the_cycle(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    with patch("custom_components.roommind.coordinator.activated_since", return_value=False):
        await home.cycle()
    assert home.coordinator._power_budget_manager.status().reserved_watts == 0


@pytest.mark.asyncio
async def test_a_manual_start_keeps_and_adds_reservations(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    budget = home.coordinator._power_budget_manager
    await home.cycle()
    home.states[AC].state = home.states[OTHER].state = "off"
    budget.begin_cycle(hass, home.store.get_settings(), {})
    for start in list(budget._starts):
        del budget._starts[start]
    assert budget.request_heat_pump(AREA, 2000, False)  # A cycle is under way
    with pytest.raises(ValueError, match="insufficient_power"):
        home.entity(STUDIO)._manual_activation_guard("heat")
    budget.end_cycle()
    home.entity(STUDIO)._manual_activation_guard("heat")
    budget.begin_cycle(hass, home.store.get_settings(), {})  # The AC does not report on yet
    assert budget.status().reserved_watts == 2000


@pytest.mark.asyncio
async def test_a_manual_start_also_waits_its_turn_after_a_hold(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry, watts=500)
    home.states[OTHER].state = "off"
    await home.suspend()
    await home.resume()
    home.entity(AREA)._manual_activation_guard("heat")
    with pytest.raises(ValueError, match="start_in_progress"):
        home.entity(STUDIO)._manual_activation_guard("heat")


@pytest.mark.asyncio
async def test_the_preview_counts_open_starts_without_changing_them(hass, mock_config_entry):
    home = TwoRooms(hass, mock_config_entry)
    await home.cycle()
    started, waiting = (AREA, STUDIO) if home.started(AC) else (STUDIO, AREA)
    budget = home.coordinator._power_budget_manager
    budget._grants["camera"] = 1  # A cycle is under way
    before = (dict(budget._starts), dict(budget._grants))
    preview = build_control_preview(hass, home.store.get_settings(), home.rooms, home.coordinator, "heating")
    assert preview["rooms"][started]["would_allow"]
    assert not preview["rooms"][waiting]["would_allow"]
    assert (budget._starts, budget._grants) == before


@pytest.mark.asyncio
async def test_a_started_dehumidifier_is_reserved():
    from custom_components.roommind.managers.dehumidifier_manager import DehumidifierManager

    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    manager = DehumidifierManager(hass)
    manager.runtime["switch.dryer"] = MagicMock(command_at=-1000.0, on_since=0.0)
    device = {
        "entity_id": "switch.dryer",
        "reason": None,
        "requested": True,
        "state": "off",
        "config": {"power_watts": 250},
        "target_humidity": None,
    }
    budget = MagicMock()
    budget.request_heat_pump.return_value = True
    with patch.object(manager, "_apply_start_mode", AsyncMock()):
        await manager._apply_device(device, budget)
    budget.start.assert_called_once_with("dehumidifier:switch.dryer")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "mode", "expected"),
    [
        ("set_hvac_mode", "heat", True),
        ("set_temperature", "heat", True),
        ("set_hvac_mode", "off", False),
        ("set_hvac_mode", "fan_only", False),
        ("set_temperature", None, False),
    ],
)
async def test_only_commands_that_can_start_a_device_count(hass, service, mode, expected):
    entity_id = f"climate.{service}_{mode}"
    began = time.monotonic()
    hass.services.async_call = AsyncMock(side_effect=RuntimeError("cloud down"))
    with pytest.raises(RuntimeError):
        await async_climate_call(hass, service, {"entity_id": entity_id, "hvac_mode": mode})
    assert activated_since(entity_id, began) is expected
    assert not activated_since(entity_id, time.monotonic() + 1)


def test_loads_tell_running_from_unavailable_and_find_their_power(hass):
    changed = datetime.now(UTC)
    states = {
        "climate.a": SimpleNamespace(state="auto", attributes={}),
        "climate.b": SimpleNamespace(state="unavailable", attributes={}),
        "climate.c": SimpleNamespace(state="fan_only", attributes={}),
        "sensor.a": SimpleNamespace(
            state="1.2", attributes={"unit_of_measurement": "kW"}, last_changed=changed, last_reported=changed
        ),
        "switch.on": SimpleNamespace(state="on", attributes={}),
        "switch.lost": SimpleNamespace(state="unavailable", attributes={}),
    }
    hass.states.get = MagicMock(side_effect=states.get)

    def room(name, **extra):
        return {
            "heat_pump_power_watts": 900,
            "devices": [{"entity_id": f"climate.{name}", "type": "ac", "power_sensor_entity_id": f"sensor.{name}"}],
            **extra,
        }

    rooms = {
        "a": room("a", dehumidifier={"entity_id": "switch.on", "power_watts": 250}),
        "b": room("b", dehumidifier={"entity_id": "switch.lost"}),
        "c": room("c"),
        "d": {},
    }
    assert read_loads(hass, EnergyManager(hass), rooms) == {
        "running_loads": {"a": 900, "dehumidifier:switch.on": 250},
        "unknown": {"b", "dehumidifier:switch.lost"},
        "measured": {"a": [(1200, changed)]},
    }


@pytest.mark.parametrize(("state", "mode"), [("auto", "heating"), ("cool", "cooling"), ("dry", "dry")])
def test_a_running_load_is_sized_for_its_mode(hass, state, mode):
    hass.states.get = MagicMock(return_value=SimpleNamespace(state=state, attributes={}))
    energy = EnergyManager(hass)
    with patch.object(energy, "budget_power_w", return_value=700) as size:
        read_loads(hass, energy, {"a": {"devices": [{"entity_id": AC, "type": "ac"}]}})
    size.assert_called_once_with("a", mode, 0.0)


def _live(current, mode="heating", **extra):
    return {"current_temp": current, "heat_target": 20, "cool_target": 25, "requested_mode": mode, **extra}


def test_a_warm_room_never_goes_before_a_cold_one():
    assert _coordination_priority(_live(19)) > _coordination_priority(_live(24))
    assert _coordination_priority(_live(26, "cooling")) > _coordination_priority(_live(20, "cooling"))
    assert _coordination_priority(_live(15, "idle")) == _coordination_priority(_live(30, "idle")) == 0
    assert _coordination_priority(_live(21, predicted_temp=19)) > _coordination_priority(_live(21, predicted_temp=23))


def test_waiting_raises_the_priority_up_to_one_degree():
    now = time.time()
    base = _coordination_priority(_live(19.5))
    assert base < _coordination_priority(_live(19.5, power_budget_waiting_since=now - 600)) < base + 10
    assert _coordination_priority(_live(19.5, power_budget_waiting_since=now - 86400)) == base + 10
    assert _coordination_priority(_live(19.5, power_budget_waiting_since=now + 3600)) == base
