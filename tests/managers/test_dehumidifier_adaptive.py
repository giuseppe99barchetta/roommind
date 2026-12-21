"""Over-dry latch, pre-night drying, laundry runs and daily usage of the dehumidifier manager."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.roommind.managers.dehumidifier_manager import DehumidifierManager
from custom_components.roommind.managers.power_budget_manager import PowerBudgetManager

MOD = "custom_components.roommind.managers.dehumidifier_manager"
WARNING = {"bed": ("warning", 72, True, "dehumidifier", 45)}


@pytest.fixture
def ctl(monkeypatch):
    clock = [1000.0]
    wall = [1_000_000.0]
    phase = ["day"]
    monkeypatch.setattr(f"{MOD}.monotonic", lambda: clock[0])
    monkeypatch.setattr(f"{MOD}.time", lambda: wall[0])
    monkeypatch.setattr(f"{MOD}.night_phase", lambda room, now, lead: phase[0] if lead or phase[0] == "night" else None)
    states = {
        "humidifier.dry": SimpleNamespace(
            state="off",
            attributes={
                "device_class": "dehumidifier",
                "min_humidity": 35,
                "max_humidity": 85,
                "mode": "auto",
                "available_modes": ["auto", "clothes_dry"],
            },
        ),
        "select.fan": SimpleNamespace(state="low", attributes={"options": ["low", "medium", "high"]}),
    }
    hass = SimpleNamespace(states=SimpleNamespace(get=states.get), services=SimpleNamespace(async_call=AsyncMock()))
    manager = DehumidifierManager(hass)
    rooms = {
        "bed": {
            "dehumidifier": {
                "entity_id": "humidifier.dry",
                "min_off_minutes": 0,
                "min_run_minutes": 0,
                "fan_entity": "select.fan",
                "laundry_mode": "clothes_dry",
                "laundry_fan_speed": "high",
                "power_watts": 250,
            },
            "humidity_comfort_enabled": True,
            "humidity_target": 56,
        }
    }

    def cycle(rh=53.5, molds=None, windows=None):
        humidities = {"bed": rh}
        manager.prepare(rooms, {}, humidities, windows or {})
        manager.collect(rooms, humidities, WARNING if molds is None else molds)
        return manager.devices["humidifier.dry"]

    return SimpleNamespace(m=manager, rooms=rooms, states=states, clock=clock, wall=wall, phase=phase, cycle=cycle)


def calls(manager, service):
    return [c.args[2] for c in manager.hass.services.async_call.call_args_list if c.args[1] == service]


# --- over-dry latch -------------------------------------------------------------------------------


def test_latch_shows_why_the_mold_request_waits(ctl):
    ctl.cycle(51.0)
    device = ctl.cycle(53.5)
    assert device["reason"] == "overdry"
    assert device["overdry_until"] == pytest.approx(ctl.wall[0] + 3 * 3600)
    assert not device["requested"]


def test_wall_near_mold_growth_skips_the_wait(ctl):
    molds = {"bed": ("warning", 76, True, "dehumidifier", 45)}
    ctl.cycle(51.0, molds)
    assert ctl.cycle(53.5, molds)["requested"]


def test_critical_wall_dries_below_the_comfort_floor(ctl):
    critical = {"bed": ("critical", 84, True, "dehumidifier", 44)}
    assert ctl.cycle(49.0, critical)["requested"]  # below comfort-5 = 51, still drying
    assert ctl.cycle(45.0, critical)["reason"] == "overdry"  # never below 45 %
    assert ctl.cycle(47.5, critical)["requested"]  # critical: no 3 h wait
    warning = {"bed": ("warning", 72, True, "dehumidifier", 45)}
    assert not ctl.cycle(49.0, warning)["requested"]  # the comfort floor is back


def test_pre_night_dries_once_more_before_quiet_hours(ctl):
    ctl.cycle(51.0)
    ctl.phase[0] = "pre_night"
    assert ctl.cycle(53.5)["requested"]


def test_latch_survives_a_paused_mold_request(ctl):
    ctl.cycle(51.0)
    ctl.cycle(54.0, molds={})  # prevention paused (e.g. quiet hours)
    assert not ctl.cycle(54.0)["requested"]  # back, but still within the wait


def test_latch_does_not_block_comfort_demand(ctl):
    ctl.cycle(51.0)
    assert ctl.cycle(62.0)["requested"]  # comfort start: target 56 + tolerance 5
    assert ctl.m.requests["bed"] == "comfort"


# --- laundry --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_laundry_runs_regardless_of_humidity_with_its_mode_and_fan(ctl):
    ctl.cycle(40.0, molds={})
    until = ctl.m.start_laundry("humidifier.dry", 120)
    assert until == ctl.wall[0] + 7200
    device = ctl.cycle(40.0, molds={})
    assert device["requested"] and device["reason"] is None
    assert device["target_humidity"] == 35  # device minimum: keep drying
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "turn_on") == [{"entity_id": "humidifier.dry"}]
    assert calls(ctl.m, "set_mode") == [{"entity_id": "humidifier.dry", "mode": "clothes_dry"}]
    assert ctl.m.runtime["humidifier.dry"].start_reason == "laundry"
    ctl.states["humidifier.dry"].state = "on"
    ctl.states["humidifier.dry"].attributes["mode"] = "clothes_dry"
    ctl.clock[0] += 61
    ctl.m.hass.services.async_call.reset_mock()
    ctl.cycle(40.0, molds={})
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "select_option") == [{"entity_id": "select.fan", "option": "high"}]  # its own speed
    ctl.states["select.fan"].state = "high"
    ctl.clock[0] += 61
    ctl.m.hass.services.async_call.reset_mock()
    ctl.phase[0] = "night"  # laundry keeps running in quiet hours, but at the quiet speed
    ctl.cycle(40.0, molds={})
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "select_option") == [{"entity_id": "select.fan", "option": "low"}]


@pytest.mark.asyncio
async def test_laundry_without_sensor_still_runs(ctl):
    ctl.cycle(50.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 60)
    humidities = {"bed": None}
    ctl.m.prepare(ctl.rooms, {}, humidities, {})
    ctl.m.collect(ctl.rooms, humidities, {})
    assert ctl.m.devices["humidifier.dry"]["requested"]


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["window", "tank_full"])
async def test_laundry_pauses_and_resumes(ctl, pause):
    rooms = ctl.rooms
    rooms["bed"]["dehumidifier"]["tank_full_entity"] = "binary_sensor.tank"
    ctl.states["binary_sensor.tank"] = SimpleNamespace(state="off", attributes={})
    ctl.cycle(40.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 120)
    if pause == "tank_full":
        ctl.states["binary_sensor.tank"].state = "on"
    device = ctl.cycle(40.0, molds={}, windows={"bed": pause == "window"})
    assert device["reason"] == ("window_open" if pause == "window" else pause)
    assert not device["requested"]
    ctl.states["binary_sensor.tank"].state = "off"
    device = ctl.cycle(40.0, molds={})
    assert device["requested"] and device["laundry_until"] is not None


def test_laundry_time_stands_still_while_paused(ctl):
    ctl.cycle(40.0, molds={})
    until = ctl.m.start_laundry("humidifier.dry", 120)
    for _ in range(10):  # 10 min with the window open: the unit is off
        ctl.clock[0] += 60
        ctl.cycle(40.0, molds={}, windows={"bed": True})
    assert ctl.m.laundry["humidifier.dry"]["until"] == pytest.approx(until + 600, abs=1)
    ctl.states["humidifier.dry"].state = "on"
    ctl.m.runtime["humidifier.dry"].command = True
    ctl.clock[0] += 60
    ctl.cycle(40.0, molds={})  # running: no more extension
    assert ctl.m.laundry["humidifier.dry"]["until"] == pytest.approx(until + 600, abs=1)
    ctl.m.load_laundry({"humidifier.dry": {"until": 5.0, "paused": "x", "previous": {}}})
    assert ctl.m.laundry["humidifier.dry"]["paused"] == 0.0


def test_laundry_extends_when_started_again(ctl):
    ctl.cycle(40.0, molds={})
    first = ctl.m.start_laundry("humidifier.dry", 60)
    assert ctl.m.start_laundry("humidifier.dry", 30) == first + 1800


@pytest.mark.asyncio
async def test_laundry_end_restores_previous_state(ctl):
    ctl.cycle(40.0, molds={})  # unit off, mode auto, fan low
    ctl.m.start_laundry("humidifier.dry", 60)
    ctl.states["humidifier.dry"].state = "on"
    ctl.states["humidifier.dry"].attributes["mode"] = "clothes_dry"
    ctl.states["select.fan"].state = "high"
    ctl.m.runtime["humidifier.dry"].command = True  # as if our turn_on was acknowledged
    ctl.cycle(40.0, molds={})
    ctl.wall[0] += 3601
    ctl.clock[0] += 3601
    device = ctl.cycle(40.0, molds={})
    assert device["laundry_until"] is None
    ctl.m.hass.services.async_call.reset_mock()
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "set_mode") == [{"entity_id": "humidifier.dry", "mode": "auto"}]
    assert calls(ctl.m, "select_option") == [{"entity_id": "select.fan", "option": "low"}]
    assert calls(ctl.m, "turn_off") == [{"entity_id": "humidifier.dry"}]
    assert ctl.m.runtime["humidifier.dry"].stop_reason == "laundry_end"
    assert ctl.m.laundry == {} and ctl.m.laundry_dirty


@pytest.mark.asyncio
async def test_laundry_overrides_manual_mode_and_hands_back(ctl):
    ctl.rooms["bed"]["dehumidifier"]["mode"] = "manual"
    assert ctl.cycle(40.0, molds={})["reason"] == "manual"
    ctl.m.start_laundry("humidifier.dry", 60)
    assert ctl.cycle(40.0, molds={})["requested"]
    ctl.m.stop_laundry("humidifier.dry")
    assert ctl.cycle(40.0, molds={})["reason"] == "manual"
    await ctl.m.apply(PowerBudgetManager())  # the restore still runs in manual mode
    assert calls(ctl.m, "turn_off") == []  # it was off and still is


@pytest.mark.asyncio
async def test_user_switching_off_ends_laundry_and_gives_back_mode_and_fan(ctl):
    ctl.cycle(40.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 60)
    ctl.cycle(40.0, molds={})
    await ctl.m.apply(PowerBudgetManager())  # RoomMind starts it
    ctl.states["humidifier.dry"].state = "on"
    ctl.clock[0] += 61
    ctl.cycle(40.0, molds={})
    ctl.clock[0] += 120
    ctl.states["humidifier.dry"].state = "off"
    device = ctl.cycle(40.0, molds={})
    assert device["laundry_until"] is None
    assert device["reason"] == "user_off"
    ctl.states["humidifier.dry"].attributes["mode"] = "clothes_dry"
    ctl.states["select.fan"].state = "high"
    ctl.m.hass.services.async_call.reset_mock()
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "set_mode") == [{"entity_id": "humidifier.dry", "mode": "auto"}]
    assert calls(ctl.m, "select_option") == [{"entity_id": "select.fan", "option": "low"}]
    assert calls(ctl.m, "turn_off") == []  # already off by the user


@pytest.mark.asyncio
async def test_stop_before_the_unit_reports_on_still_switches_it_off(ctl):
    ctl.cycle(40.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 60)
    ctl.cycle(40.0, molds={})
    await ctl.m.apply(PowerBudgetManager())  # turn_on sent, unit still reports off
    ctl.m.stop_laundry("humidifier.dry")
    ctl.cycle(40.0, molds={})
    ctl.m.hass.services.async_call.reset_mock()
    await ctl.m.apply(PowerBudgetManager())
    assert calls(ctl.m, "turn_off") == [{"entity_id": "humidifier.dry"}]


@pytest.mark.asyncio
async def test_failed_restore_is_retried(ctl):
    ctl.cycle(40.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 60)
    ctl.states["humidifier.dry"].attributes["mode"] = "clothes_dry"
    ctl.m.stop_laundry("humidifier.dry")
    ctl.cycle(40.0, molds={})
    ctl.m.hass.services.async_call.side_effect = RuntimeError("rejected")
    await ctl.m.apply(PowerBudgetManager())
    assert ctl.m.devices["humidifier.dry"]["reason"] == "error"
    assert "humidifier.dry" in ctl.m._restore
    ctl.m.hass.services.async_call.side_effect = None
    ctl.cycle(40.0, molds={})
    await ctl.m.apply(PowerBudgetManager())
    assert "humidifier.dry" not in ctl.m._restore


def test_laundry_survives_restart_and_ignores_garbage(ctl):
    ctl.m.load_laundry(
        {
            "humidifier.dry": {"until": ctl.wall[0] + 600, "previous": {"on": False, "mode": "auto", "fan": 3}},
            "humidifier.bad": {"until": "soon"},
            "x": 5,
        }
    )
    assert set(ctl.m.laundry) == {"humidifier.dry"}
    assert ctl.m.laundry["humidifier.dry"]["previous"]["fan"] is None
    assert ctl.cycle(40.0, molds={})["requested"]


def test_learning_skips_laundry_runs(ctl):
    ctl.cycle(60.0, molds={})
    ctl.m.start_laundry("humidifier.dry", 60)
    ctl.states["humidifier.dry"].state = "on"
    ctl.m.runtime["humidifier.dry"].command = True
    for rh in (60.0, 50.0):
        ctl.cycle(rh, molds={})
        ctl.clock[0] += 700
    assert ctl.m.runtime["humidifier.dry"].k_n == [0, 0, 0]
    assert ctl.m.devices["humidifier.dry"]["forecast_minutes"] is None


# --- daily usage ----------------------------------------------------------------------------------


def test_daily_usage_counts_runtime_cycles_and_estimated_energy(ctl):
    ctl.cycle(50.0, molds={})
    ctl.states["humidifier.dry"].state = "on"
    for _ in range(4):
        ctl.clock[0] += 60
        ctl.cycle(50.0, molds={})
    ctl.clock[0] += 3600  # HA paused: not counted beyond the step cap
    today = ctl.cycle(50.0, molds={})["today"]
    assert today["cycles"] == 1
    assert today["run_min"] == 6  # 4 x 1 min + the 2 min cap
    assert today["energy"] == "estimated"
    assert today["energy_wh"] == round(250 * 6 / 60)
    assert ctl.m.runtime["humidifier.dry"].start_reason == "manual"


def test_measured_power_is_flagged(ctl):
    ctl.rooms["bed"]["dehumidifier"]["power_entity"] = "sensor.p"
    ctl.states["sensor.p"] = SimpleNamespace(state="200", attributes={"unit_of_measurement": "W"})
    ctl.states["humidifier.dry"].state = "on"
    ctl.cycle(50.0, molds={})
    ctl.clock[0] += 60
    today = ctl.cycle(50.0, molds={})["today"]
    assert today["energy"] == "measured"


def test_usage_persists_and_rolls_over(ctl):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    yesterday = (dt_util.now().date() - timedelta(days=1)).isoformat()
    ctl.cycle(50.0, molds={})
    ctl.m.learned["humidifier.dry"]["today"].update(date=yesterday, cycles=7)
    device = ctl.cycle(50.0, molds={})
    assert device["yesterday"]["cycles"] == 7 and device["today"]["cycles"] == 0
    fresh = DehumidifierManager(ctl.m.hass)
    fresh.load_learned(ctl.m.learned | {"humidifier.x": {"k": [0.3] * 3, "k_n": [0] * 3, "today": {"date": 1}}})
    assert fresh.learned["humidifier.dry"]["yesterday"]["cycles"] == 7
    assert "today" not in fresh.learned["humidifier.x"]
    ctl.m.learned["humidifier.dry"]["today"]["date"] = "1999-01-01"
    assert ctl.cycle(50.0, molds={})["yesterday"] is None  # a gap of days is not "yesterday"
