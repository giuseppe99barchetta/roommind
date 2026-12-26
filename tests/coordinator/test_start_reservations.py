"""Start reservations, recovery turns and priority in real control cycles."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import Context, Event

from custom_components.roommind import async_setup_entry, async_track_homekit_calls
from custom_components.roommind.climate import RoomMindClimate, RoomMindOverrideClimate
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
    # The meter has not shown the first start yet: one start at a time
    assert data["rooms"][waiting]["power_budget_reason"] == "start_in_progress"
    assert data["rooms"][waiting]["power_budget_waiting_since"] <= time.time()
    home.meter(600)  # A new value, still without the first AC: then it is the power
    data = await home.cycle()
    assert data["rooms"][waiting]["power_budget_reason"] == "insufficient_power"
    home.coordinator.data = data
    sensor = RoomMindComfortScoreSensor(home.coordinator, waiting)
    assert sensor.extra_state_attributes["power_budget_reason"] == "insufficient_power"


@pytest.mark.asyncio
async def test_rooms_that_fit_start_one_meter_reading_apart(hass, mock_config_entry):
    """Three heads started in one cycle once tripped the supply, though each one fitted."""
    home = TwoRooms(hass, mock_config_entry, watts=1000)
    data = await home.cycle()
    first, second = (AC, OTHER) if home.started(AC) else (OTHER, AC)
    assert home.started(first) and not home.started(second)
    waiting = STUDIO if second == OTHER else AREA
    assert data["rooms"][waiting]["power_budget_reason"] == "start_in_progress"
    home.meter(600)  # A newer meter value: the second start may go (the first stays reserved)
    data = await home.cycle()
    assert home.started(second)
    assert data["rooms"][waiting]["power_budget_reason"] is None
    assert data["rooms"][waiting]["power_budget_waiting_since"] is None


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
    # Granted, but no start command went out: the grant is not carried into the next cycle
    with patch.object(home.coordinator, "_gate_start", return_value=False):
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
    budget._last_start = None
    assert budget.request_heat_pump(AREA, 2000, False)  # A cycle is under way
    with pytest.raises(ValueError, match="start_in_progress"):
        home.entity(STUDIO)._manual_activation_guard("heat")
    budget.end_cycle()
    # Only a check: the grant holds until the cycle that sends the start takes it on
    home.entity(STUDIO)._manual_activation_guard("heat")
    assert budget.status().reserved_watts == 2000
    assert not budget.request_heat_pump(AREA, 2000, False)
    budget.start(STUDIO)  # The start command went out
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
    manager.runtime["switch.dryer"] = MagicMock(command_at=-1000.0, on_since=0.0, cycle_slot=None)
    device = {
        "entity_id": "switch.dryer",
        "reason": None,
        "running_reason": None,
        "requested": True,
        "state": "off",
        "config": {"power_watts": 250},
        "target_humidity": None,
        "laundry_until": None,
        "requesting_rooms": [],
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


class ManualHome(TwoRooms):
    """The studio is less cold than the other room, so only a manual request puts it first."""

    def __init__(self, hass, entry, *, studio=20.5, **kwargs):
        super().__init__(hass, entry, studio=studio, **kwargs)

        async def update(area_id, changes):
            self.rooms[area_id].update(changes)

        self.store.async_update_room = AsyncMock(side_effect=update)
        self.budget = self.coordinator._power_budget_manager

    async def ask(self, area_id=STUDIO, *, user="person", temperature=22.0, cls=RoomMindClimate):
        entity = cls(self.coordinator, area_id)
        entity.hass = self.hass
        entity.async_set_context(Context(user_id=user))
        await entity.async_set_temperature(temperature=temperature)
        return entity


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [RoomMindClimate, RoomMindOverrideClimate])
async def test_a_manual_request_starts_before_a_colder_room(hass, mock_config_entry, cls):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    data = await home.cycle()
    assert data["rooms"][AREA]["coordination_priority"] >= data["rooms"][STUDIO]["coordination_priority"]
    await home.ask(cls=cls)
    data = await home.cycle()
    assert data["rooms"][STUDIO]["coordination_rank"] == 1
    assert data["rooms"][STUDIO]["power_budget_reason"] == "insufficient_power"
    assert data["rooms"][AREA]["power_budget_reason"] == "manual_priority"
    home.meter(500)
    await home.cycle()
    assert home.started(OTHER) and not home.started(AC)
    home.meter(501)
    data = await home.cycle()
    assert home.budget.priorities() == []
    assert data["rooms"][AREA]["power_budget_reason"] == "insufficient_power"


@pytest.mark.asyncio
async def test_an_automation_gets_no_priority(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    await home.cycle()
    home.states[OTHER].state = "off"
    await home.ask(user=None)
    assert home.budget.priorities() == []


@pytest.mark.asyncio
async def test_a_homekit_call_is_a_request_but_an_automation_it_triggers_is_not(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    hass.bus.async_listen = MagicMock()
    unsub = async_track_homekit_calls(hass, home.coordinator)
    assert unsub is hass.bus.async_listen.return_value
    event_type, listener = hass.bus.async_listen.call_args.args
    assert event_type == "homekit_state_change"

    call = Context()  # HomeKit fires its event and calls the service with one context
    listener(Event(event_type, {}, context=call))
    entity = home.entity(STUDIO)
    entity.async_set_context(Context(parent_id=call.id))
    await entity.async_set_temperature(temperature=22.0)
    assert home.budget.priorities() == []
    entity.async_set_context(call)
    await entity.async_set_temperature(temperature=22.0)
    assert home.budget.priorities() == [STUDIO]


@pytest.mark.asyncio
async def test_setup_listens_for_homekit_calls_until_unload(hass, mock_config_entry):
    hass.data = {"roommind": {"store": MagicMock()}}
    hass.bus.async_listen = MagicMock(side_effect=lambda event_type, _listener: event_type)
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    mock_config_entry.async_on_unload = MagicMock()
    module = "custom_components.roommind."
    with (
        patch(f"{module}RoomMindCoordinator", return_value=MagicMock(async_config_entry_first_refresh=AsyncMock())),
        patch(f"{module}_async_register_panel", AsyncMock()),
        patch(f"{module}_async_register_card", AsyncMock()),
        patch(f"{module}_async_check_version_mismatch", AsyncMock()),
    ):
        assert await async_setup_entry(hass, mock_config_entry)
    mock_config_entry.async_on_unload.assert_any_call("homekit_state_change")


@pytest.mark.asyncio
async def test_only_turning_a_room_on_to_auto_is_a_request(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    entity = home.entity(STUDIO)
    entity.async_set_context(Context(user_id="person"))
    await entity.async_set_hvac_mode(HVACMode.AUTO)
    assert home.budget.priorities() == []
    await entity.async_set_hvac_mode(HVACMode.OFF)
    assert home.budget.priorities() == []
    await entity.async_set_hvac_mode(HVACMode.AUTO)
    assert home.budget.priorities() == [STUDIO]


@pytest.mark.asyncio
async def test_a_legacy_override_turned_on_is_a_request(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    entity = RoomMindOverrideClimate(home.coordinator, STUDIO)
    entity.hass = hass
    entity.async_set_context(Context(user_id="person"))
    await entity.async_set_hvac_mode(HVACMode.OFF)
    assert home.budget.priorities() == []
    await entity.async_set_hvac_mode(HVACMode.HEAT)
    assert home.budget.priorities() == [STUDIO]


@pytest.mark.asyncio
async def test_a_request_ends_when_it_is_cancelled_or_replaced(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    for change in ({"override_heat": None, "override_cool": None}, {"override_heat": 20.0}):
        await home.ask()
        home.studio.update(change)
        await home.cycle()
        assert home.budget.priorities() == []


@pytest.mark.asyncio
async def test_a_request_ends_when_its_room_is_gone_or_warm_enough(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    await home.ask()
    home.states[STUDIO_TEMP].state = "23"
    await home.cycle()
    assert home.budget.priorities() == []
    home.states[STUDIO_TEMP].state = "20.5"
    await home.ask()
    del home.rooms[STUDIO]
    await home.cycle()
    assert home.budget.priorities() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", [None, "compressor", "unavailable", "held", "estimate", "control", "failure"])
async def test_a_request_that_waits_for_something_else_blocks_nobody(hass, mock_config_entry, blocker):
    """The studio needs more power than there is, so only the blocker decides."""
    home = ManualHome(hass, mock_config_entry, watts=1000)
    home.studio["heat_pump_power_watts"] = 9000
    home.meter(3900)
    await home.cycle()
    await home.ask()
    process = home.coordinator._async_process_room

    async def fail(room, *args, **kwargs):
        if room["area_id"] == STUDIO:
            raise RuntimeError("broken")
        return await process(room, *args, **kwargs)

    patches = {
        "compressor": patch.object(
            home.coordinator._compressor_manager, "check_can_activate", side_effect=lambda eid: eid != OTHER
        ),
        "held": patch("custom_components.roommind.coordinator.is_held", side_effect=lambda eid: eid == OTHER),
        "failure": patch.object(home.coordinator, "_async_process_room", fail),
    }
    if blocker == "unavailable":
        home.states[OTHER].state = "unavailable"
    elif blocker == "estimate":
        home.studio["heat_pump_power_watts"] = 0
    elif blocker == "control":
        home.studio["climate_control_enabled"] = False
    with patches.get(blocker, patch("time.tzset", create=True)):
        home.meter(500)
        await home.cycle()
        assert bool(home.started(AC)) == (blocker is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", [None, "window", "window_pending", "temperature", "held"])
async def test_a_refused_request_that_cannot_start_is_kept_but_blocks_nobody(hass, mock_config_entry, blocker):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    await home.ask()
    budget = home.budget
    assert budget.denial(STUDIO) == "insufficient_power"
    state = {"requested_mode": "heating", "current_temp": 20.5, "window_open": False}
    if blocker == "window":
        state.update(requested_mode="idle", window_open=True)
    elif blocker == "window_pending":
        # An unresolved sensor forces idle without saying the room needs nothing: the priority stays
        state.update(requested_mode="idle", window_pending=True)
    elif blocker == "temperature":
        state.update(requested_mode="idle", current_temp=None)
    with patch("custom_components.roommind.coordinator.is_held", return_value=blocker == "held"):
        home.coordinator._update_manual_priority(STUDIO, home.studio, state)
    assert budget.priorities() == [STUDIO]
    assert not budget.request_heat_pump(AREA, 50, False)
    assert budget.denial(AREA) == ("insufficient_power" if blocker else "manual_priority")


@pytest.mark.asyncio
async def test_a_request_newer_than_the_cycle_is_left_alone(hass, mock_config_entry):
    home = ManualHome(hass, mock_config_entry)
    home.meter(3900)
    await home.cycle()
    snapshot = dict(home.studio)
    await home.ask()
    home.coordinator._update_manual_priority(STUDIO, snapshot, {"requested_mode": "idle", "current_temp": 20.5})
    assert home.budget.priorities() == [STUDIO]
    assert not home.budget.request_heat_pump(AREA, 50, False)
    assert home.budget.denial(AREA) == "manual_priority"


@pytest.mark.asyncio
async def test_a_second_head_of_a_running_room_needs_its_own_reservation(hass, mock_config_entry):
    """One running head does not let the room's other head start past the budget (HS-20)."""
    home = TwoRooms(hass, mock_config_entry, studio=25.0)
    home.room["acs"] = [AC, "climate.living_2"]
    home.room["devices"] = [*home.room["devices"], {"entity_id": "climate.living_2", "type": "ac", "role": "auto"}]
    home.weather(room=17.0, outdoor=10.0)
    home.states[AC] = home.ac("heat", hvac_action="heating")
    home.states["climate.living_2"] = home.ac("off")
    home.meter(3200)  # 100 W left: not enough for another 2000 W head
    await home.cycle()
    assert not home.started("climate.living_2")
    home.store.get_settings()["power_budget_max_watts"] = 6000  # Now it fits
    await home.cycle()
    assert home.started("climate.living_2")
