"""Over-dry latch, pre-night drying, laundry runs and daily usage of the dehumidifier manager."""

from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.roommind.managers.dehumidifier_manager import DehumidifierManager, open_vacation_slot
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


# --- laundry at night on a unit whose laundry mode locks the fan ----------------------------------


def _midea(ctl, *, start_mode="", modes=("manual", "auto", "clothes_dry"), refuses_mode=False, fan_works=True):
    """A unit that obeys, but keeps the fan on high in clothes_dry (and always when *fan_works* is false)."""
    unit, fan = ctl.states["humidifier.dry"], ctl.states["select.fan"]
    unit.attributes.update(mode="auto", available_modes=list(modes))
    ctl.rooms["bed"]["dehumidifier"]["start_mode"] = start_mode
    fan.state = "high"

    async def call(domain, service, data, **kwargs):
        if service in ("turn_on", "turn_off"):
            unit.state = service[5:]
        elif service == "set_humidity":
            unit.attributes["humidity"] = data["humidity"]
        elif service == "set_mode" and not refuses_mode:
            unit.attributes["mode"] = data["mode"]
            if data["mode"] == "clothes_dry":
                fan.state = "high"
        elif service == "select_option" and fan_works and unit.attributes["mode"] != "clothes_dry":
            fan.state = data["option"]

    ctl.m.hass.services.async_call.side_effect = call
    return unit, fan


async def _run(ctl, seconds=30, rh=53.5, molds=None):
    ctl.clock[0] += seconds
    ctl.wall[0] += seconds
    device = ctl.cycle(rh, molds or {})
    await ctl.m.apply(PowerBudgetManager())
    return device


def _modes(ctl):
    return [c["mode"] for c in calls(ctl.m, "set_mode")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("start_mode", "quiet_mode"), [("", "manual"), ("auto", "auto"), ("clothes_dry", "manual")])
async def test_laundry_leaves_a_fan_locking_mode_for_the_night_only(ctl, start_mode, quiet_mode):
    unit, fan = _midea(ctl, start_mode=start_mode)
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl)
    assert (unit.attributes["mode"], fan.state) == ("clothes_dry", "high")

    ctl.phase[0] = "night"
    ctl.m.hass.services.async_call.reset_mock()
    for _ in range(10):
        device = await _run(ctl)
    sent = [c.args[1] for c in ctl.m.hass.services.async_call.call_args_list]
    assert sent == ["set_mode", "select_option"]  # the mode first, then the fan; each accepted at once
    assert (unit.state, unit.attributes["mode"], fan.state) == ("on", quiet_mode, "low")
    assert device["reason"] is None and not device["night_fan_unverified"]

    ctl.phase[0] = "day"
    for _ in range(4):
        await _run(ctl)
    assert (unit.state, unit.attributes["mode"]) == ("on", "clothes_dry")


@pytest.mark.asyncio
async def test_laundry_started_at_night_never_uses_the_fan_locking_mode(ctl):
    unit, fan = _midea(ctl)
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl)
    assert _modes(ctl) == ["manual"]
    assert (unit.state, fan.state) == ("on", "low")


@pytest.mark.asyncio
@pytest.mark.parametrize("speed", ["high", "low"])
async def test_a_refused_quiet_mode_is_asked_a_few_times_without_fan_commands(ctl, speed):
    unit, fan = _midea(ctl, refuses_mode=True)
    fan.state = speed
    unit.attributes["mode"] = "clothes_dry"
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(20):
        await _run(ctl, 60)
    assert _modes(ctl) == ["manual"] * 3
    assert calls(ctl.m, "select_option") == []
    assert unit.state == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize("by_timer", [True, False])
async def test_mold_run_retries_the_fan_after_a_laundry_run_that_stayed_loud(ctl, by_timer):
    """No other mode to use, so the fan stays high; the unit is off and still reads high afterwards."""
    unit, fan = _midea(ctl, modes=("auto", "clothes_dry"))
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 10)
    for _ in range(8):
        await _run(ctl, 60)
    assert len(calls(ctl.m, "select_option")) == 3  # the limit still holds
    if not by_timer:
        ctl.m.stop_laundry("humidifier.dry")
    for _ in range(3):
        await _run(ctl, 60)
    assert (unit.state, fan.state, unit.attributes["mode"]) == ("off", "high", "auto")

    for _ in range(4):
        device = await _run(ctl, 60, molds=WARNING)
    assert device["reason"] is None and device["start_reason"] == "mold"
    assert (unit.state, fan.state) == ("on", "low")


@pytest.mark.asyncio
async def test_a_stuck_mold_run_stays_stopped_until_the_mode_changes(ctl):
    unit, _ = _midea(ctl, fan_works=False)
    ctl.phase[0] = "night"
    for _ in range(20):
        device = await _run(ctl, 60, molds=WARNING)
    assert device["reason"] == "night_fan_stuck" and unit.state == "off"
    assert len(calls(ctl.m, "select_option")) == 3
    # A dropout loses the mode for a moment: not a mode change.
    unit.state, mode = "unavailable", unit.attributes.pop("mode")
    await _run(ctl, 60, molds=WARNING)
    unit.state, unit.attributes["mode"] = "off", mode
    assert (await _run(ctl, 60, molds=WARNING))["reason"] == "night_fan_stuck"

    unit.attributes["mode"] = "manual"
    assert (await _run(ctl, 60, molds=WARNING))["reason"] is None


@pytest.mark.asyncio
async def test_laundry_end_clears_the_fan_limit_also_when_the_mode_stays(ctl):
    unit, _ = _midea(ctl, modes=("auto", "clothes_dry"))
    unit.attributes["mode"] = "clothes_dry"  # already so before the laundry: nothing to restore
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(6):
        await _run(ctl, 60)
    assert ctl.m.runtime["humidifier.dry"].fan_tries == 3
    ctl.m.stop_laundry("humidifier.dry")
    device = await _run(ctl, 60, molds=WARNING)
    assert device["reason"] is None and device["requested"] and unit.state == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["missing", "unavailable", "no_options"])
@pytest.mark.parametrize("flapping", [True, False])
async def test_fan_select_dropouts_at_night_never_change_the_mode(ctl, lost, flapping):
    unit, fan = _midea(ctl)
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl)
    assert (unit.attributes["mode"], fan.state) == ("manual", "low")
    ctl.m.hass.services.async_call.reset_mock()
    broken = {
        "missing": None,
        "unavailable": SimpleNamespace(state="unavailable", attributes={}),
        "no_options": SimpleNamespace(state="low", attributes={}),
    }[lost]
    for i in range(10):
        ctl.states["select.fan"] = fan if flapping and i % 2 else broken
        await _run(ctl, 60)
    assert ctl.m.hass.services.async_call.call_args_list == []

    ctl.states["select.fan"], ctl.phase[0] = fan, "day"
    for _ in range(3):
        await _run(ctl, 60)
    assert _modes(ctl) == ["clothes_dry"]


@pytest.mark.asyncio
async def test_dropouts_do_not_renew_the_limits_of_a_refused_quiet_mode(ctl):
    unit, fan = _midea(ctl, refuses_mode=True)
    unit.attributes["mode"] = "clothes_dry"
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    modes = unit.attributes["available_modes"]
    for i in range(20):
        ctl.states["select.fan"] = fan if i % 2 else None
        unit.attributes["available_modes"] = modes if i % 4 else None
        await _run(ctl, 60)
    assert _modes(ctl) == ["manual"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("start_mode", ["", "clothes_dry"])
@pytest.mark.parametrize("takeover", [True, False])
async def test_mold_run_after_laundry_never_goes_back_to_the_fan_locking_mode_at_night(ctl, start_mode, takeover):
    """The unit was in clothes_dry before the laundry: more than three tries later it still dries, quietly."""
    unit, fan = _midea(ctl, start_mode=start_mode)
    unit.attributes["mode"] = "clothes_dry"
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl, 60)
    ctl.m.stop_laundry("humidifier.dry")
    if not takeover:
        await _run(ctl, 60)
        assert unit.state == "off"
    for _ in range(8):
        device = await _run(ctl, 60, molds=WARNING)
        assert device["reason"] is None and unit.state == "on"
    assert _modes(ctl) == ["manual"]  # once, for the laundry: never back
    assert fan.state == "low" and device["start_reason"] == "mold"


@pytest.mark.asyncio
async def test_night_mold_run_leaves_a_fan_locking_mode_left_from_the_day(ctl):
    unit, fan = _midea(ctl)
    unit.attributes["mode"] = "clothes_dry"
    ctl.phase[0] = "night"
    for _ in range(8):
        device = await _run(ctl, 60, molds=WARNING)
    assert _modes(ctl) == ["manual"]
    assert device["reason"] is None and (unit.state, fan.state) == ("on", "low")


@pytest.mark.asyncio
async def test_laundry_mode_stays_at_night_without_a_fan_entity(ctl):
    unit, _ = _midea(ctl)
    ctl.rooms["bed"]["dehumidifier"]["fan_entity"] = ""
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl)
    assert unit.attributes["mode"] == "clothes_dry"


async def _manual_run_after_night_laundry(ctl):
    """The user runs the unit in clothes_dry; a laundry run starts and ends at night."""
    unit, fan = _midea(ctl)
    unit.state, unit.attributes["mode"] = "on", "clothes_dry"
    ctl.phase[0] = "night"
    ctl.cycle(molds={})
    ctl.m.start_laundry("humidifier.dry", 600)
    for _ in range(4):
        await _run(ctl, 60)
    ctl.m.stop_laundry("humidifier.dry")
    for _ in range(3):
        device = await _run(ctl, 60, molds=WARNING)
    assert (unit.state, unit.attributes["mode"], fan.state) == ("on", "manual", "low")
    assert device["reason"] == "manual" and _modes(ctl) == ["manual"]
    return unit, fan


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [False, True])
async def test_user_mode_comes_back_in_the_morning_after_a_night_laundry(ctl, again):
    unit, _ = await _manual_run_after_night_laundry(ctl)
    if again:  # a second laundry run the same night keeps the user's mode, not the quiet one
        ctl.m.start_laundry("humidifier.dry", 600)
        await _run(ctl, 60)
        ctl.m.stop_laundry("humidifier.dry")
        await _run(ctl, 60)
    unit.state = "unavailable"  # not reachable when the night ends: restored once it is back
    ctl.phase[0] = "day"
    await _run(ctl, 60)
    unit.state = "on"
    for _ in range(4):
        device = await _run(ctl, 60)
    assert _modes(ctl) == ["manual", "clothes_dry"]
    assert (unit.state, unit.attributes["mode"], device["reason"]) == ("on", "clothes_dry", "manual")


@pytest.mark.asyncio
async def test_a_mode_the_user_picks_at_night_is_kept_in_the_morning(ctl):
    unit, _ = await _manual_run_after_night_laundry(ctl)
    unit.attributes["mode"] = "auto"
    await _run(ctl, 60)
    ctl.phase[0] = "day"
    for _ in range(3):
        await _run(ctl, 60)
    assert _modes(ctl) == ["manual"] and unit.attributes["mode"] == "auto"


@pytest.mark.asyncio
async def test_mold_run_after_the_user_switched_off_stays_quiet(ctl):
    unit, fan = await _manual_run_after_night_laundry(ctl)
    unit.state = "off"
    for _ in range(8):
        device = await _run(ctl, 60, molds=WARNING)
    assert device["reason"] is None and (unit.state, fan.state) == ("on", "low")
    ctl.phase[0] = "day"
    for _ in range(3):
        await _run(ctl, 60, molds=WARNING)
    assert _modes(ctl) == ["manual"]  # the user's run is over: nothing to give back


@pytest.mark.asyncio
async def test_a_unit_the_user_switched_off_at_night_is_left_alone_in_the_morning(ctl):
    unit, _ = await _manual_run_after_night_laundry(ctl)
    unit.state = "off"
    await _run(ctl, 60)
    ctl.m.hass.services.async_call.reset_mock()
    ctl.phase[0] = "day"
    for _ in range(3):
        await _run(ctl, 60)
    assert ctl.m.hass.services.async_call.call_args_list == []


@pytest.mark.asyncio
async def test_a_mode_picked_right_before_a_second_night_laundry_is_kept(ctl):
    """No cycle runs between the user's change and the start of the laundry."""
    unit, _ = await _manual_run_after_night_laundry(ctl)
    unit.attributes["mode"] = "auto"
    ctl.m.start_laundry("humidifier.dry", 600)
    await _run(ctl, 60)
    ctl.m.stop_laundry("humidifier.dry")
    await _run(ctl, 60)
    ctl.phase[0] = "day"
    for _ in range(5):
        await _run(ctl, 60)
    assert _modes(ctl) == ["manual", "manual", "auto"]
    assert (unit.state, unit.attributes["mode"]) == ("on", "auto")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "owned", "mode"), [("on", False, "clothes_dry"), ("off", False, "manual"), ("on", True, "manual")]
)
async def test_second_laundry_takes_the_deferred_mode_only_from_the_users_run(ctl, state, owned, mode):
    unit, _ = await _manual_run_after_night_laundry(ctl)
    unit.state, ctl.m.runtime["humidifier.dry"].owned_on = state, owned
    ctl.m.start_laundry("humidifier.dry", 600)
    assert ctl.m.laundry["humidifier.dry"]["previous"]["mode"] == mode


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [("available_modes",), ("mode",), ("available_modes", "mode")])
@pytest.mark.parametrize("meanwhile", [None, "off", "auto"])
async def test_morning_restore_waits_for_a_complete_reading(ctl, lost, meanwhile):
    """The unit is reachable and on, but its attributes come back later."""
    unit, _ = await _manual_run_after_night_laundry(ctl)
    saved = {key: unit.attributes.pop(key) for key in lost}
    ctl.phase[0] = "day"
    for _ in range(2):
        await _run(ctl, 60)
    assert _modes(ctl) == ["manual"]
    if meanwhile == "off":
        unit.state = "off"
        await _run(ctl, 60)
    elif meanwhile:
        saved["mode"] = meanwhile
    unit.attributes.update(saved)
    for _ in range(4):
        await _run(ctl, 60)
    assert _modes(ctl) == (["manual"] if meanwhile else ["manual", "clothes_dry"])
    assert unit.state == ("off" if meanwhile == "off" else "on")


# --- vacation limits ------------------------------------------------------------------------------


@pytest.fixture
def trip(ctl):
    """A unit with vacation limits; step() moves the clocks, runs a whole cycle and lets the unit obey."""
    config = ctl.rooms["bed"]["dehumidifier"]
    config.update(fan_entity="", min_run_minutes=5, vacation_start_rh=75, vacation_max_minutes=120)
    settings = {
        "vacation_temp": 16,
        "vacation_until": ctl.wall[0] + 30 * 86400,
        "mold_prevention_enabled": True,
        "mold_prevention_sustained_minutes": 30,
    }
    unit = ctl.states["humidifier.dry"]

    async def cycle(wall, rh=60.0, request=True, windows=None):
        mold = ("warning" if wall >= 70 else "ok", wall, request, "dehumidifier" if request else None, None)
        humidities = dict.fromkeys(ctl.rooms, rh)
        ctl.m.prepare(ctl.rooms, settings, humidities, windows or {})
        ctl.m.collect(ctl.rooms, humidities, {"bed": mold})
        await ctl.m.apply(PowerBudgetManager())
        for sent in ctl.m.hass.services.async_call.call_args_list:
            if sent.args[1] in ("turn_on", "turn_off"):
                unit.state = sent.args[1].removeprefix("turn_")
        ctl.m.hass.services.async_call.reset_mock()
        return ctl.m.devices["humidifier.dry"]

    async def step(minutes, wall, **kwargs):
        device = None
        for _ in range(minutes):
            ctl.clock[0] += 60
            ctl.wall[0] += 60
            device = await cycle(wall, **kwargs)
        return device

    return SimpleNamespace(**vars(ctl), config=config, settings=settings, unit=unit, run=cycle, step=step)


def _ran(trip, minutes):
    trip.m.prepare(trip.rooms, trip.settings, {"bed": 60.0}, {})  # the unit is known from its first cycle
    trip.m._today("humidifier.dry")["run_min"] = float(minutes)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["day", "night"])
async def test_vacation_start_needs_the_wall_there_for_the_whole_time(trip, phase):
    trip.phase[0] = phase
    trip.config["fan_entity"] = "select.fan"
    await trip.step(90, 74.0)
    assert trip.unit.state == "off" and trip.m.requests == {}
    await trip.step(30, 75.0)  # the first cycle at 75 starts the clock
    assert trip.unit.state == "off"
    await trip.step(1, 74.0)  # a dip starts it over
    await trip.step(30, 75.0)
    assert trip.unit.state == "off"
    device = await trip.step(1, 75.0)
    assert trip.unit.state == "on" and device["start_reason"] == "mold"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["day", "night"])
@pytest.mark.parametrize("request_goes_on", [True, False])
async def test_vacation_run_stops_five_points_lower_after_its_minimum_run(trip, phase, request_goes_on):
    """At night too, where the ordinary run goes on down to 63 %."""
    trip.phase[0] = phase
    trip.config["fan_entity"] = "select.fan"
    await trip.step(31, 75.0)
    await trip.step(1, 75.0)
    await trip.step(19, 69.0, request=request_goes_on)
    assert trip.unit.state == "on"
    await trip.step(2, 69.0, request=request_goes_on)
    assert trip.unit.state == "off"
    # Between the two figures nothing starts again
    await trip.step(60, 74.0)
    assert trip.unit.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["day", "night"])
async def test_vacation_run_goes_on_above_its_stop(trip, phase):
    trip.phase[0] = phase
    trip.config["fan_entity"] = "select.fan"
    await trip.step(32, 75.0)
    await trip.step(40, 70.5)
    assert trip.unit.state == "on"
    await trip.step(1, 70.0)
    assert trip.unit.state == "off"


@pytest.mark.asyncio
async def test_vacation_threshold_only_narrows_the_mold_request(trip):
    await trip.step(60, 85.0, request=False)
    assert trip.unit.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", ["vacation_start_rh", "vacation_max_minutes"])
async def test_one_vacation_limit_is_enough_to_ignore_comfort(trip, removed):
    del trip.config[removed]
    await trip.step(40, 60.0, rh=75.0, request=False)
    assert trip.unit.state == "off" and trip.m.requests == {}
    # Without a start figure the ordinary mold request decides
    await trip.step(2, 66.0, rh=60.0)
    assert trip.unit.state == ("on" if removed == "vacation_start_rh" else "off")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no_fields", "no_vacation", "over"])
async def test_without_limits_or_vacation_comfort_works_as_before(trip, case):
    if case == "no_fields":
        del trip.config["vacation_start_rh"], trip.config["vacation_max_minutes"]
    else:
        trip.settings["vacation_until"] = None if case == "no_vacation" else trip.wall[0] - 1
    _ran(trip, 500)
    device = await trip.step(1, 60.0, rh=75.0, request=False)
    assert trip.unit.state == "on" and device["start_reason"] == "comfort" and device["vacation"] is None


@pytest.mark.asyncio
async def test_daily_limit_stops_the_run_until_midnight_and_survives_a_restart(trip, monkeypatch):
    await trip.step(32, 85.0)
    assert trip.unit.state == "on"
    trip.m.dirty = False
    ran = 1
    while trip.unit.state == "on":
        device = await trip.step(1, 85.0)
        ran += 1
        assert ran < 125
    assert device["stop_reason"] == "vacation_limit" and 119 <= device["today"]["run_min"] <= 121
    assert trip.m.dirty  # saved in this very cycle
    device = await trip.step(60, 85.0)
    assert trip.unit.state == "off" and device["reason"] == "vacation_limit"

    fresh = DehumidifierManager(trip.m.hass)
    fresh.load_learned(deepcopy(trip.m.learned))
    fresh.prepare(trip.rooms, trip.settings, {"bed": 60.0}, {})
    assert fresh.devices["humidifier.dry"]["reason"] == "vacation_limit"

    tomorrow = dt_util.now() + timedelta(days=1)
    monkeypatch.setattr(f"{MOD}.dt_util", SimpleNamespace(now=lambda: tomorrow))
    await trip.step(1, 85.0)
    assert trip.unit.state == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ran", "min_run", "starts"), [(100, 5, True), (101, 5, False), (90, 30, True), (91, 30, False)]
)
async def test_no_start_with_less_than_a_minimum_run_left(trip, ran, min_run, starts):
    trip.config["min_run_minutes"] = min_run
    _ran(trip, ran)
    await trip.step(31, 85.0)
    assert (trip.unit.state == "on") is starts


@pytest.mark.asyncio
async def test_daily_limit_never_cuts_the_minimum_run(trip):
    """E.g. the vacation starts on a day the unit already ran for hours."""
    trip.settings["vacation_until"] = None
    _ran(trip, 300)
    await trip.step(2, 85.0)
    assert trip.unit.state == "on"
    trip.settings["vacation_until"] = trip.wall[0] + 86400
    await trip.step(18, 85.0)
    assert trip.unit.state == "on"
    device = await trip.step(3, 85.0)
    assert trip.unit.state == "off" and device["stop_reason"] == "vacation_limit"


@pytest.mark.asyncio
async def test_zero_minutes_never_starts_but_laundry_and_manual_runs_work(trip):
    trip.config["vacation_max_minutes"] = 0
    device = await trip.step(120, 90.0)
    assert trip.unit.state == "off" and device["reason"] == "vacation_limit"
    trip.unit.state = "on"  # by hand
    device = await trip.step(60, 90.0)
    assert trip.unit.state == "on" and device["reason"] == "manual"
    trip.unit.state = "off"
    await trip.step(1, 90.0)
    trip.m.start_laundry("humidifier.dry", 180)
    device = await trip.step(120, 90.0)
    assert trip.unit.state == "on" and device["laundry_until"] is not None
    trip.m.stop_laundry("humidifier.dry")
    await trip.step(2, 90.0)
    assert trip.unit.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["tank_full", "unavailable", "window_open", "user_off", "manual"])
async def test_other_pauses_keep_their_reason_during_vacation(trip, case):
    await trip.step(32, 85.0)
    assert trip.unit.state == "on"
    windows = None
    if case == "tank_full":
        trip.config["tank_full_entity"] = "binary_sensor.tank"
        trip.states["binary_sensor.tank"] = SimpleNamespace(state="on", attributes={})
        trip.unit.state = "off"
    elif case == "unavailable":
        trip.unit.state = "unavailable"
    elif case == "window_open":
        windows = {"bed": True}
    elif case == "user_off":
        trip.unit.state = "off"
    else:
        trip.config["mode"] = "manual"
    device = await trip.step(1, 85.0, windows=windows)
    assert device["reason"] == case
    assert (device["vacation"] is None) is (case == "manual")
    state = trip.unit.state
    await trip.step(5, 85.0, windows=windows)
    assert trip.unit.state == state


@pytest.mark.asyncio
async def test_end_of_vacation_hands_the_run_back_to_the_ordinary_rules(trip):
    await trip.step(35, 76.0)
    assert trip.unit.state == "on"
    _ran(trip, 119)
    trip.settings["vacation_until"] = None
    device = await trip.step(40, 66.0)  # below the vacation stop, above the ordinary one; past the daily limit
    assert trip.unit.state == "on" and device["requesting_rooms"] == ["bed"]


@pytest.mark.asyncio
async def test_a_second_unit_without_limits_still_dries_for_comfort(trip):
    trip.rooms["bath"] = {"dehumidifier": {"entity_id": "switch.b", "served_area_ids": ["bed"], "min_off_minutes": 0}}
    trip.states["switch.b"] = SimpleNamespace(state="off", attributes={})
    await trip.step(1, 60.0, rh=75.0, request=False)
    assert trip.m.assignments == {"bed": "switch.b"}


@pytest.mark.asyncio
async def test_switching_off_by_hand_holds_an_hour_between_the_vacation_figures(trip):
    """The wall still asks as always, only the vacation start ignores it: the user's OFF is not over."""
    await trip.step(33, 76.0)
    await trip.step(1, 74.0)
    assert trip.unit.state == "on"
    trip.unit.state = "off"
    device = await trip.step(1, 74.0)
    assert device["reason"] == "user_off"
    for _ in range(58):
        device = await trip.step(1, 76.0)
        assert trip.unit.state == "off" and device["reason"] == "user_off"
    await trip.step(3, 76.0)
    assert trip.unit.state == "on"


@pytest.mark.asyncio
async def test_switching_off_by_hand_is_over_once_nothing_asks_during_vacation(trip):
    await trip.step(33, 76.0)
    trip.unit.state = "off"
    device = await trip.step(1, 74.0)
    assert device["reason"] == "user_off"
    await trip.step(1, 60.0, rh=50.0, request=False)
    device = await trip.step(1, 60.0, rh=50.0, request=False)
    assert device["reason"] != "user_off"


@pytest.mark.asyncio
async def test_a_new_vacation_start_counts_its_own_time(trip):
    trip.config["vacation_start_rh"] = 65
    await trip.step(30, 69.0)
    assert trip.unit.state == "off"
    trip.config["vacation_start_rh"] = 75
    await trip.step(30, 75.0)
    assert trip.unit.state == "off"
    await trip.step(1, 75.0)
    assert trip.unit.state == "on"


# --- vacation start times -------------------------------------------------------------------------

ROME = ZoneInfo("Europe/Rome")


@pytest.fixture
def timed(trip, monkeypatch):
    """The unit of an empty house at 08:59 with two start times; the wall clock drives the local time."""
    trip.wall[0] = datetime(2026, 12, 27, 8, 59, tzinfo=ROME).timestamp()
    monkeypatch.setattr(
        f"{MOD}.dt_util", SimpleNamespace(now=lambda: datetime.fromtimestamp(trip.wall[0], ROME)), raising=True
    )
    trip.settings["vacation_until"] = trip.wall[0] + 30 * 86400
    trip.config.update(
        vacation_start_rh=68,
        vacation_stop_rh=65,
        vacation_max_minutes=120,
        vacation_times=["09:00", "18:00"],
        vacation_cycle_minutes=60,
    )
    trip.starts = []

    async def step(minutes, wall, request=False, **kwargs):
        """Minutes with prevention itself not asking, noting the local time of each start."""
        device = None
        for _ in range(minutes):
            before = trip.unit.state
            device = await trip.step(1, wall, request=request, **kwargs)
            if before == "off" and trip.unit.state == "on":
                trip.starts.append(f"{datetime.fromtimestamp(trip.wall[0], ROME):%H:%M}")
        return device

    async def until(clock, wall, **kwargs):
        device = None
        while f"{datetime.fromtimestamp(trip.wall[0], ROME):%H:%M}" != clock:
            device = await step(1, wall, **kwargs)
        return device

    return SimpleNamespace(**{**vars(trip), "step": step, "until": until, "trip": trip})


def _restart(timed, *, minutes=0, state=None):
    """A restart of HA: a new manager with what the store holds, *minutes* later."""
    old = timed.m
    learned, owned, laundry = deepcopy(old.learned), deepcopy(old.owned_state()), deepcopy(old.laundry)
    for area_map in (timed.clock, timed.wall):
        area_map[0] += minutes * 60
    if state is not None:
        timed.unit.state = state
    fresh = DehumidifierManager(old.hass)
    old.__dict__.clear()
    old.__dict__.update(fresh.__dict__)  # the rig keeps its reference
    old.load_learned(learned)
    old.load_owned(owned)
    old.load_laundry(laundry)


@pytest.mark.asyncio
async def test_start_time_starts_at_once_without_prevention_asking(timed):
    """68 % is enough by itself: no sustained time, no request of prevention; the unit really has to dry."""
    device = await timed.step(1, 68.0, rh=58.0)
    assert timed.starts == ["09:00"]
    assert device["start_reason"] == "mold" and device["requesting_rooms"] == ["bed"]
    # The wall at 60 % needs the air at 51 %: the comfort target of 56 % would let the unit idle
    assert device["target_humidity"] == 51


@pytest.mark.asyncio
async def test_two_short_cycles_a_day_and_nothing_in_between(timed):
    device = await timed.until("09:59", 85.0, rh=75.0, request=True)
    assert timed.unit.state == "on" and device["vacation"]["stop_rh"] == 65
    device = await timed.step(1, 85.0, rh=75.0, request=True)
    assert timed.unit.state == "off" and device["stop_reason"] == "vacation_schedule"
    device = await timed.until("17:59", 90.0, rh=75.0, request=True)
    assert timed.starts == ["09:00"] and device["reason"] == "vacation_schedule"
    device = await timed.until("08:59", 90.0, rh=75.0, request=True)
    assert timed.starts == ["09:00", "18:00"]
    assert device["yesterday"]["run_min"] == 120 and device["yesterday"]["cycles"] == 2
    await timed.step(1, 90.0)
    assert timed.starts == ["09:00", "18:00", "09:00"]


@pytest.mark.asyncio
async def test_wall_is_judged_at_the_start_time_only(timed):
    device = await timed.step(1, 67.9)
    assert timed.unit.state == "off" and device["reason"] == "vacation_schedule"
    await timed.until("17:59", 80.0, request=True)
    assert timed.starts == []
    await timed.step(1, 80.0)
    assert timed.starts == ["18:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["day", "night"])
async def test_cycle_stops_at_the_stop_figure_and_does_not_come_back(timed, phase):
    timed.phase[0] = phase
    timed.config["fan_entity"] = "select.fan"
    await timed.until("09:30", 65.1)  # below the start: it was not reached at 09:00
    assert timed.starts == []
    await timed.until("18:30", 68.0)
    assert timed.starts == ["18:00"] and timed.unit.state == "on"
    await timed.step(1, 65.1)
    assert timed.unit.state == "on"
    device = await timed.step(1, 65.0)
    assert timed.unit.state == "off" and device["stop_reason"] in ("demand_met", "night")
    await timed.step(60, 90.0, request=True)
    assert timed.starts == ["18:00"]


@pytest.mark.asyncio
async def test_night_cycle_ends_on_time_with_a_wet_wall(timed):
    """The ordinary night run would go on down to its stop."""
    timed.phase[0] = "night"
    timed.config["fan_entity"] = "select.fan"
    await timed.until("10:00", 85.0, request=True)
    assert timed.unit.state == "off" and timed.starts == ["09:00"]


@pytest.mark.asyncio
async def test_cycle_keeps_the_minimum_run(timed):
    await timed.step(1, 68.0)
    await timed.step(19, 60.0)
    assert timed.unit.state == "on"
    await timed.step(2, 60.0)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_empty_stop_start_and_length_use_the_defaults(timed):
    for key in ("vacation_start_rh", "vacation_stop_rh", "vacation_cycle_minutes", "vacation_max_minutes"):
        del timed.config[key]
    await timed.step(1, 65.0)
    device = await timed.until("09:59", 60.1)
    assert timed.unit.state == "on" and (device["vacation"]["start_rh"], device["vacation"]["stop_rh"]) == (65, 60)
    await timed.step(1, 60.1)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_default_length_covers_a_longer_minimum_run(timed):
    del timed.config["vacation_cycle_minutes"], timed.config["vacation_max_minutes"]
    timed.config["min_run_minutes"] = 90
    await timed.until("10:29", 80.0)
    assert timed.unit.state == "on"
    await timed.step(1, 80.0)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_stop_figure_works_without_start_times_too(trip):
    trip.config.update(vacation_start_rh=68, vacation_stop_rh=66)
    await trip.step(60, 68.0)
    assert trip.unit.state == "on"
    await trip.step(1, 66.1)
    assert trip.unit.state == "on"
    await trip.step(1, 66.0)
    assert trip.unit.state == "off"


@pytest.mark.asyncio
async def test_a_stop_figure_or_cycle_length_alone_changes_nothing(trip):
    del trip.config["vacation_start_rh"], trip.config["vacation_max_minutes"]
    trip.config.update(vacation_stop_rh=60, vacation_cycle_minutes=30, vacation_times=[])
    device = await trip.step(1, 60.0, rh=75.0, request=False)
    assert trip.unit.state == "on" and device["vacation"] is None and device["start_reason"] == "comfort"


@pytest.mark.asyncio
async def test_daily_maximum_holds_over_the_cycles(timed):
    timed.config["vacation_max_minutes"] = 80
    await timed.until("18:00", 85.0)
    assert timed.starts == ["09:00", "18:00"]
    device = await timed.step(25, 85.0)
    assert timed.unit.state == "off" and device["stop_reason"] == "vacation_limit"
    assert 79 <= device["today"]["run_min"] <= 82


@pytest.mark.asyncio
async def test_no_cycle_with_less_than_a_minimum_run_left(timed):
    _ran(timed, 101)
    await timed.step(5, 85.0)
    assert timed.starts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["tank_full", "window_open", "user_off", "manual_run", "prevention_off", "dry_air"])
async def test_a_blocked_start_time_is_skipped_not_made_up_for(timed, case):
    kwargs = {}
    if case == "tank_full":
        timed.config["tank_full_entity"] = "binary_sensor.tank"
        timed.states["binary_sensor.tank"] = SimpleNamespace(state="on", attributes={})
    elif case == "window_open":
        kwargs["windows"] = {"bed": True}
    elif case == "user_off":
        timed.wall[0] -= 600
        timed.m.prepare(timed.rooms, timed.settings, {"bed": 60.0}, {})
        timed.m.runtime["humidifier.dry"].user_off_until = timed.clock[0] + 3600
        await timed.step(10, 85.0)
    elif case == "manual_run":
        timed.m.prepare(timed.rooms, timed.settings, {"bed": 60.0}, {})
        timed.unit.state = "on"
    elif case == "prevention_off":
        timed.settings["mold_prevention_enabled"] = False
    else:
        kwargs["rh"] = 51.0  # 5 below the room's target
    await timed.step(2, 72.0, **kwargs)
    assert timed.starts == []
    # Everything fine again within the time a late start would still be allowed
    if case == "tank_full":
        timed.states["binary_sensor.tank"].state = "off"
    elif case == "user_off":
        timed.m.runtime["humidifier.dry"].user_off_until = -1.0
    elif case == "manual_run":
        timed.unit.state = "off"
    timed.settings["mold_prevention_enabled"] = True
    await timed.until("17:59", 85.0)
    assert timed.starts == []
    await timed.step(1, 85.0)
    assert timed.starts == ["18:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unavailable", "sensor", "wall", "guessed_wall", "min_off", "power_budget"])
@pytest.mark.parametrize(("minutes", "starts"), [(14, ["09:14"]), (15, [])])
async def test_what_may_pass_by_itself_delays_a_start_for_a_quarter_at_most(timed, case, minutes, starts, monkeypatch):
    kwargs, wall = {}, 85.0
    if case == "unavailable":
        timed.unit.state = "unavailable"
    elif case == "sensor":
        kwargs["rh"] = None
    elif case in ("wall", "guessed_wall"):
        real = timed.m.collect
        lost = (None,) * 5 if case == "wall" else ("critical", 85.0, False, None, None, False)
        timed.m.collect = lambda rooms, humidities, molds: real(rooms, humidities, {"bed": lost})
    elif case == "min_off":
        timed.config["min_off_minutes"] = 600
    else:
        monkeypatch.setattr(PowerBudgetManager, "request_heat_pump", lambda *args, **kw: False)
    await timed.step(minutes, wall, **kwargs)
    assert timed.starts == [] and timed.unit.state != "on"
    if case == "unavailable":
        timed.unit.state = "off"
    elif case in ("wall", "guessed_wall"):
        timed.m.collect = real
    elif case == "power_budget":
        monkeypatch.setattr(PowerBudgetManager, "request_heat_pump", lambda *args, **kw: True)
    timed.config["min_off_minutes"] = 0
    await timed.step(30, 85.0)
    assert timed.starts == starts


@pytest.mark.asyncio
async def test_a_start_the_unit_never_followed_is_sent_again(timed):
    await timed.step(1, 85.0)
    timed.unit.state = "off"  # the command got lost: it was never seen on
    timed.starts.clear()
    await timed.step(2, 85.0)
    assert timed.starts == ["09:01"] or timed.starts == ["09:02"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["user", "tank", "tank_stays_on", "window", "shed", "laundry"])
async def test_an_interrupted_cycle_is_over(timed, how):
    timed.config["tank_full_entity"] = "binary_sensor.tank"
    tank = timed.states["binary_sensor.tank"] = SimpleNamespace(state="off", attributes={})
    await timed.step(25, 85.0)
    assert timed.unit.state == "on"
    kwargs = {}
    if how in ("tank", "tank_stays_on"):
        tank.state = "on"
    if how in ("user", "tank"):
        timed.unit.state = "off"
    elif how == "window":
        kwargs["windows"] = {"bed": True}
    elif how == "shed":
        await timed.m.shed("humidifier.dry", 60)
        timed.unit.state = "off"
    elif how == "laundry":
        timed.m.start_laundry("humidifier.dry", 5)
    await timed.step(2, 85.0, **kwargs)
    tank.state = "off"
    if how == "user":
        timed.m.runtime["humidifier.dry"].user_off_until = -1.0
    if how == "laundry":
        await timed.step(8, 85.0)
    timed.starts.clear()
    await timed.step(1, 85.0)
    assert timed.unit.state == "off"
    await timed.until("17:59", 85.0)
    assert timed.starts == []


@pytest.mark.asyncio
async def test_switching_off_by_hand_blocks_a_start_time_within_the_hour(timed):
    timed.config["vacation_times"] = ["09:00", "09:40"]
    await timed.until("09:30", 85.0)
    timed.unit.state = "off"
    device = await timed.step(5, 85.0)
    assert device["reason"] == "user_off"
    await timed.until("12:00", 85.0)
    assert timed.starts == ["09:00"]


@pytest.mark.asyncio
async def test_a_start_time_during_a_cycle_does_not_make_it_longer(timed):
    timed.config["vacation_times"] = ["09:00", "09:30"]
    await timed.until("10:00", 85.0)
    assert timed.unit.state == "off"
    await timed.until("17:00", 85.0)
    assert timed.starts == ["09:00"]


# restarts


@pytest.mark.asyncio
@pytest.mark.parametrize("boot", ["on", "unavailable"])
async def test_restart_during_a_cycle_keeps_its_end(timed, boot):
    await timed.until("09:50", 70.0)
    ran = timed.m._today("humidifier.dry")["run_min"]
    _restart(timed, minutes=2, state=boot)
    await timed.step(2, 66.0)  # below the start, above the stop
    timed.unit.state = "on"
    device = await timed.step(2, 66.0)
    assert device["today"]["run_min"] >= round(ran) and device["today"]["cycles"] == 1
    assert timed.unit.state == "on"
    await timed.until("10:01", 85.0)
    assert timed.unit.state == "off"
    await timed.until("17:59", 85.0)
    assert timed.starts == ["09:00"]


@pytest.mark.asyncio
async def test_restart_past_the_end_of_a_cycle_stops_the_unit(timed):
    await timed.until("09:50", 85.0)
    _restart(timed, minutes=30)
    await timed.step(1, 85.0)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("start_wall", [85.0, 60.0])
async def test_restart_right_after_a_start_time_does_not_repeat_it(timed, start_wall):
    """Started and gone off meanwhile, or already skipped."""
    await timed.step(3, start_wall)
    timed.starts.clear()
    _restart(timed, minutes=2, state="off")
    await timed.until("17:59", 85.0)
    assert timed.starts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("down", "starts"), [(8, ["09:12"]), (20, [])])
async def test_restart_over_a_start_time_catches_up_for_a_short_time(timed, down, starts):
    """Down from 08:59; the minimum off time counts from the boot."""
    timed.config["min_off_minutes"] = 5
    timed.m.prepare(timed.rooms, timed.settings, {"bed": 60.0}, {})
    _restart(timed, minutes=down - 1)
    await timed.until("17:59", 85.0)
    assert timed.starts == starts


@pytest.mark.parametrize(
    "cycle",
    [None, "x", {}, {"slot": 1, "until": 0, "rooms": []}, {"slot": "a", "until": "b", "rooms": []}]
    + [{"slot": "a", "until": float("nan"), "rooms": []}, {"slot": "a", "until": 0, "rooms": None}],
)
def test_a_malformed_saved_cycle_is_ignored(ctl, cycle):
    ctl.cycle()
    learned = deepcopy(ctl.m.learned)
    learned["humidifier.dry"]["cycle"] = cycle
    fresh = DehumidifierManager(ctl.m.hass)
    fresh.load_learned(learned)
    assert "humidifier.dry" in fresh.learned and "cycle" not in fresh.learned["humidifier.dry"]


# clock


def _slots(monkeypatch, start, hours, times):
    """The start times of every minute from *start* on, each once, with the local time it opened at."""
    seen = {}
    for minute in range(hours * 60):
        now = datetime.fromtimestamp(start.timestamp() + minute * 60, ROME)
        monkeypatch.setattr(f"{MOD}.dt_util", SimpleNamespace(now=lambda now=now: now))
        if (slot := open_vacation_slot(times)) is not None:
            seen.setdefault(slot, []).append(minute)
    assert all(minutes == list(range(minutes[0], minutes[0] + 15)) for minutes in seen.values())
    return {s: f"{datetime.fromtimestamp(start.timestamp() + m[0] * 60, ROME):%H:%M%z}" for s, m in seen.items()}


def test_clock_changes_neither_lose_nor_repeat_a_start_time(monkeypatch):
    times = ["02:30", "09:00"]
    assert _slots(monkeypatch, datetime(2027, 3, 28, tzinfo=ROME), 12, times) == {
        "2027-03-28 02:30": "03:30+0200",
        "2027-03-28 09:00": "09:00+0200",
    }
    assert _slots(monkeypatch, datetime(2027, 10, 31, tzinfo=ROME), 12, times) == {
        "2027-10-31 02:30": "02:30+0200",
        "2027-10-31 09:00": "09:00+0100",
    }


def test_a_start_time_before_midnight_is_still_open_after_it(monkeypatch):
    assert _slots(monkeypatch, datetime(2026, 12, 31, 23, 50, tzinfo=ROME), 1, ["23:55"]) == {
        "2026-12-31 23:55": "23:55+0100"
    }


# vacation and rooms


@pytest.mark.asyncio
async def test_end_of_vacation_during_a_cycle_hands_it_to_the_ordinary_rules(timed):
    await timed.until("09:30", 85.0)
    timed.settings["vacation_until"] = None
    device = await timed.until("10:30", 66.0, request=True)  # prevention still asks: past the cycle's end
    assert timed.unit.state == "on" and device["vacation"] is None
    await timed.step(1, 60.0, rh=54.0)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_start_times_do_nothing_without_a_vacation_or_in_manual(timed):
    timed.config["mode"] = "manual"
    await timed.step(5, 85.0, request=True)
    assert timed.starts == []
    timed.config["mode"] = "auto"
    timed.settings["vacation_until"] = None
    await timed.until("11:00", 60.0, rh=54.0)
    assert timed.starts == []
    await timed.step(1, 72.0, request=True)  # the ordinary rules, at any time
    assert timed.starts == ["11:01"]


@pytest.mark.asyncio
async def test_a_run_from_before_the_vacation_ends_between_start_times(timed):
    timed.settings["vacation_until"] = None
    timed.wall[0] += 3600
    await timed.step(30, 72.0, request=True)
    assert timed.unit.state == "on"
    timed.settings["vacation_until"] = timed.wall[0] + 86400
    await timed.step(2, 85.0, request=True)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_only_rooms_at_the_start_figure_get_the_cycle(timed):
    timed.rooms["bath"] = {}
    timed.config["served_area_ids"] = ["bath"]
    real = timed.m.collect
    bath = [67.0]
    timed.m.collect = lambda rooms, humidities, molds: real(
        rooms, humidities, {**molds, "bath": ("ok", bath[0], False, None, None)}
    )
    device = await timed.step(1, 70.0)
    assert device["requesting_rooms"] == ["bed"]
    await timed.step(25, 65.0)  # the other room is above the stop, but never asked
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_a_night_run_from_before_the_vacation_ends_too(timed):
    """Held neither by the night's own stop nor by the wet wall."""
    timed.settings["vacation_until"] = None
    timed.phase[0] = "night"
    timed.config["fan_entity"] = "select.fan"
    timed.wall[0] += 3600
    await timed.step(30, 85.0, request=True)
    assert timed.unit.state == "on"
    timed.settings["vacation_until"] = timed.wall[0] + 86400
    await timed.step(2, 85.0, request=True)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
async def test_the_three_hour_wait_after_dry_air_does_not_cost_a_start_time(timed):
    timed.wall[0] -= 1800
    await timed.step(5, 72.0, rh=50.0, request=True)  # prevention asks, the air is too dry: the wait begins
    assert "bed" in timed.m._mold_dry
    await timed.until("09:00", 72.0, rh=58.0, request=True)
    assert timed.starts == ["09:00"]


# what counts is the moment of the start time


@pytest.mark.asyncio
async def test_a_unit_offline_at_the_start_time_skips_it(timed):
    timed.wall[0] -= 600
    await timed.step(9, 85.0)
    timed.unit.state = "unavailable"
    await timed.until("09:04", 85.0)
    timed.unit.state = "off"
    await timed.until("17:59", 85.0)
    assert timed.starts == []
    await timed.step(1, 85.0)
    assert timed.starts == ["18:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("boot", "starts"), [(5, ["09:05"]), (20, [])])
async def test_a_unit_not_seen_since_a_restart_gets_a_short_time_to_come_back(timed, boot, starts):
    """Restart *boot* minutes before 09:05, when the unit reports again."""
    timed.unit.state = "unavailable"
    timed.wall[0] += (5 - boot) * 60
    await timed.until("09:04", 85.0)
    timed.unit.state = "off"
    await timed.until("17:59", 85.0)
    assert timed.starts == starts


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("case", ["wall", "dry_air", "prevention_off"])
async def test_a_start_time_refused_during_the_minimum_off_time_stays_refused(timed, case, restart):
    timed.config["min_off_minutes"] = 600
    timed.settings["mold_prevention_enabled"] = case != "prevention_off"
    device = await timed.step(1, 67.0 if case == "wall" else 70.0, rh=51.0 if case == "dry_air" else 60.0)
    assert device["reason"] == "min_off"
    timed.settings["mold_prevention_enabled"] = True
    if restart:
        _restart(timed, minutes=1)
    timed.config["min_off_minutes"] = 0
    await timed.until("17:59", 70.0)
    assert timed.starts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("later", "starts"), [(67.0, ["09:05"]), (65.0, [])])
async def test_a_start_time_accepted_during_the_minimum_off_time_stays_accepted(timed, later, starts):
    """Unless the wall is already down to the stop figure."""
    timed.config["min_off_minutes"] = 600
    await timed.step(5, 70.0)
    timed.config["min_off_minutes"] = 0
    await timed.until("09:30", later)
    assert timed.starts == starts


@pytest.mark.asyncio
async def test_a_room_below_the_start_does_not_join_a_delayed_cycle(timed):
    timed.rooms["bath"] = {}
    timed.config.update(served_area_ids=["bath"], min_off_minutes=600)
    real, bath = timed.m.collect, [67.0]
    timed.m.collect = lambda rooms, humidities, molds: real(
        rooms, humidities, {**molds, "bath": ("ok", bath[0], False, None, None)}
    )
    await timed.step(3, 70.0)
    bath[0], timed.config["min_off_minutes"] = 75.0, 0
    device = await timed.step(1, 70.0)
    assert timed.unit.state == "on" and device["requesting_rooms"] == ["bed"]


@pytest.mark.asyncio
async def test_a_dropout_over_another_start_time_does_not_end_the_running_cycle(timed):
    timed.config["vacation_times"] = ["09:00", "09:30"]
    await timed.until("09:29", 85.0)
    timed.unit.state = "unavailable"
    await timed.step(3, 85.0)
    timed.unit.state = "on"
    await timed.until("09:59", 85.0)
    assert timed.unit.state == "on"
    await timed.step(1, 85.0)
    assert timed.unit.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("open_at_nine", [True, False])
async def test_a_window_behind_a_missing_sensor_still_skips_the_start_time(timed, open_at_nine):
    await timed.step(1, 85.0, rh=None, windows={"bed": open_at_nine})
    await timed.until("09:30", 85.0)
    assert timed.starts == ([] if open_at_nine else ["09:01"])


@pytest.mark.asyncio
async def test_each_room_is_judged_at_its_own_first_reading(timed):
    """One below the start is out at once, one without a reading may still ask."""
    timed.rooms["bath"] = {}
    timed.config["served_area_ids"] = ["bath"]
    real, bath = timed.m.collect, [None]
    timed.m.collect = lambda rooms, humidities, molds: real(
        rooms, humidities, {**molds, "bath": ("ok", bath[0], False, None, None)}
    )
    await timed.step(2, 67.0)
    assert timed.starts == []
    bath[0] = 70.0
    device = await timed.step(1, 80.0)
    assert timed.starts == ["09:02"] and device["requesting_rooms"] == ["bath"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("bed", "starts"), [(67.0, []), (70.0, ["09:01"])])
async def test_a_served_rooms_window_counts_before_its_wall_is_known(timed, bed, starts):
    """The other room keeps its cycle."""
    timed.rooms["bath"] = {}
    timed.config["served_area_ids"] = ["bath"]
    real, bath = timed.m.collect, [None]
    timed.m.collect = lambda rooms, humidities, molds: real(
        rooms, humidities, {**molds, "bath": ("ok", bath[0], False, None, None)}
    )
    timed.config["min_off_minutes"] = 600
    await timed.step(1, bed, windows={"bath": True})
    bath[0], timed.config["min_off_minutes"] = 70.0, 0
    device = await timed.step(1, bed)
    assert timed.starts == starts and device["requesting_rooms"] == (["bed"] if starts else [])
    await timed.until("17:59", bed)
    assert timed.starts == starts


@pytest.mark.asyncio
@pytest.mark.parametrize("block", ["tank", "air_floor", None])
async def test_a_block_behind_an_unreachable_unit_skips_the_start_time(timed, block):
    """Right after a restart the unit may still come back, but not to a full tank or too dry a host room."""
    timed.unit.state = "unavailable"
    timed.config["tank_full_entity"] = "binary_sensor.tank"
    tank = timed.states["binary_sensor.tank"] = SimpleNamespace(state="off", attributes={})
    if block == "tank":
        tank.state = "on"
    elif block == "air_floor":
        timed.rooms["bath"] = {}
        timed.config["served_area_ids"] = ["bath"]
        timed.rooms["bed"]["humidity_target"] = 45  # the dry-air floor stays out of it
    await timed.step(1, 70.0, rh=45.0 if block == "air_floor" else 60.0)
    tank.state = timed.unit.state = "off"
    await timed.until("17:59", 70.0)
    assert timed.starts == ([] if block else ["09:01"])
