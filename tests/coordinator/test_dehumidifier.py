"""Physical humidity control runs independently of room thermal mode."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from .conftest import SAMPLE_ROOM, _create_coordinator, _make_store_mock, make_mock_states_get


def setup_control(hass, entry, *, mode="heat", device_state="off", manual=False, settings=None):
    area = SAMPLE_ROOM["area_id"]
    room = {
        **SAMPLE_ROOM,
        "room_hvac_mode": mode,
        "humidity_comfort_enabled": True,
        "devices": [*SAMPLE_ROOM["devices"], {"entity_id": "climate.ac_unit", "type": "ac"}],
        "dehumidifier": {"entity_id": "switch.dryer", "mode": "manual" if manual else "auto", "min_off_minutes": 0},
    }
    store = _make_store_mock({area: room}, settings)
    hass.data = {"roommind": {"store": store}}
    hass.states.get = MagicMock(
        side_effect=make_mock_states_get(
            temp="18.0" if mode == "heat" else "27.0" if mode == "cool" else "24.0",
            humidity="80",
            outdoor_temp="24" if mode == "cool" else "10",
            extra={
                "switch.dryer": (device_state, {}),
                "climate.ac_unit": (
                    "off",
                    {"hvac_modes": ["off", "heat", "cool", "dry"], "min_temp": 16, "max_temp": 30},
                ),
            },
        )
    )
    hass.services.async_call = AsyncMock()
    return _create_coordinator(hass, entry), store, room


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,thermal", [("heat", "heating"), ("cool", "cooling"), ("off", "idle")])
async def test_dedicated_comfort_does_not_replace_thermal_mode(hass, mock_config_entry, mode, thermal):
    coordinator, _, room = setup_control(hass, mock_config_entry, mode=mode)
    result = await coordinator._async_update_data()
    live = result["rooms"][room["area_id"]]
    assert live["mode"] == thermal
    assert live["dehumidifier"]["assigned_entity_id"] == "switch.dryer"
    assert any(c.args[:2] == ("switch", "turn_on") for c in hass.services.async_call.call_args_list)
    assert not any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list)
    assert room["room_hvac_mode"] == mode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "manual,available,expects_dry", [(False, "off", False), (True, "off", False), (False, "unavailable", True)]
)
async def test_ac_fallback_only_for_physical_unavailability(hass, mock_config_entry, manual, available, expects_dry):
    coordinator, _, _ = setup_control(hass, mock_config_entry, mode="off", device_state=available, manual=manual)
    await coordinator._async_update_data()
    assert any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list) is expects_dry


@pytest.mark.asyncio
async def test_disabled_automation_sends_no_dehumidifier_commands(hass, mock_config_entry):
    coordinator, _, _ = setup_control(hass, mock_config_entry, settings={"climate_control_active": False})
    await coordinator._async_update_data()
    assert not any(c.args[0] in ("humidifier", "switch", "climate") for c in hass.services.async_call.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("humidity_comfort", [False, True])
async def test_running_manual_dehumidifier_is_not_claimed_or_stopped(hass, mock_config_entry, humidity_comfort):
    coordinator, _, room = setup_control(hass, mock_config_entry, mode="off", device_state="on")
    room["humidity_comfort_enabled"] = humidity_comfort
    result = await coordinator._async_update_data()
    status = result["rooms"][room["area_id"]]["dehumidifier"]
    assert status["devices"][0]["reason"] == "manual"
    assert status["assigned_entity_id"] is None
    assert not any(c.args[0] == "switch" for c in hass.services.async_call.call_args_list)
    assert not any(c.args[2].get("hvac_mode") == "dry" for c in hass.services.async_call.call_args_list)


@pytest.mark.asyncio
async def test_mold_prefers_dedicated_without_dry_temperature_or_runtime_limits(hass, mock_config_entry):
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, _, room = setup_control(hass, mock_config_entry, settings=settings)
    result = await coordinator._async_update_data()
    live = result["rooms"][room["area_id"]]
    assert live["mold_prevention_strategy"] == "dehumidifier", {
        k: live.get(k)
        for k in (
            "current_temp",
            "current_humidity",
            "mold_risk_level",
            "mold_surface_rh",
            "mold_prevention_active",
            "dehumidifier",
        )
    }
    assert live["mode"] == "heating"
    assert live["dehumidifier"]["request"] == "mold"
    coordinator._mold_manager._prevention_started[room["area_id"]] -= 4 * 3600
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["mold_prevention_strategy"] == "dehumidifier"


@pytest.mark.asyncio
async def test_native_action_reported_without_claiming_switch_compressor_is_running(hass, mock_config_entry):
    coordinator, _, room = setup_control(hass, mock_config_entry)
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["humidity_action"] == "idle"


def _owned_saves(store):
    return [c.args[0] for c in store.async_save_settings.call_args_list if "dehumidifier_owned" in c.args[0]]


@pytest.mark.asyncio
async def test_ownership_is_saved_once_when_roommind_starts_the_unit(hass, mock_config_entry):
    coordinator, store, _ = setup_control(hass, mock_config_entry)
    await coordinator._async_update_data()
    assert _owned_saves(store) == [{"dehumidifier_owned": ["switch.dryer"]}]
    await coordinator._async_update_data()
    assert len(_owned_saves(store)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("owned,reason", [(["switch.dryer"], None), ([], "manual")])
async def test_running_unit_owned_before_a_restart_stays_roommind_controlled(hass, mock_config_entry, owned, reason):
    coordinator, store, room = setup_control(
        hass, mock_config_entry, mode="off", device_state="on", settings={"dehumidifier_owned": owned}
    )
    result = await coordinator._async_update_data()
    assert result["rooms"][room["area_id"]]["dehumidifier"]["devices"][0]["reason"] == reason
    assert _owned_saves(store) == []  # unchanged ownership: nothing to write


@pytest.mark.asyncio
async def test_laundry_start_persists_and_runs_on_a_dry_room(hass, mock_config_entry):
    coordinator, store, _ = setup_control(hass, mock_config_entry, manual=True)
    await coordinator._async_update_data()
    coordinator.async_request_refresh = AsyncMock()
    result = await coordinator.async_start_laundry("switch.dryer", 90)
    assert result["until"] is not None
    saved = store.async_save_settings.call_args.args[0]["dehumidifier_laundry"]
    assert saved["switch.dryer"]["previous"] == {"on": False, "owned": False, "mode": None, "fan": None}
    hass.services.async_call.reset_mock()
    await coordinator._async_update_data()
    assert any(c.args[:2] == ("switch", "turn_on") for c in hass.services.async_call.call_args_list)
    assert (await coordinator.async_stop_laundry("switch.dryer"))["stopped"] is True
    assert store.async_save_settings.call_args.args[0]["dehumidifier_laundry"] == {}


@pytest.mark.asyncio
async def test_laundry_on_unknown_device_is_refused(hass, mock_config_entry):
    from homeassistant.exceptions import ServiceValidationError

    coordinator, _, _ = setup_control(hass, mock_config_entry)
    await coordinator._async_update_data()
    with pytest.raises(ServiceValidationError):
        await coordinator.async_start_laundry("switch.other", 60)


@pytest.mark.asyncio
async def test_night_mold_run_survives_a_reload_and_keeps_its_minimum_run(hass, mock_config_entry, monkeypatch):
    """Integrated sequence of the 00:52 case: start, ON seen 30 s later, wall dips, reload, stop at 65 %."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room.update(night_mode_enabled=True, night_start="00:00", night_end="23:59", humidity_comfort_enabled=False)
    area = room["area_id"]

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    def services():
        names = [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"]
        hass.services.async_call.reset_mock()
        return names

    async def cycle(surface, seconds, *, level="ok"):
        clock[0] += seconds
        with patch(
            "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=(level, surface)
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]

    unit("off")
    status = await cycle(70.0, 0, level="warning")
    assert services() == ["turn_on"] and status["request"] == "mold"
    unit("on")
    status = await cycle(70.0, 30, level="warning")  # the ON is seen 30 s later
    assert services() == [] and status["devices"][0]["mold_night"]
    status = await cycle(64.0, 150)  # 00:55: the wall dips, the minimum run holds
    assert services() == [] and status["devices"][0]["requesting_rooms"] == [area]
    saved = _owned_saves(store)[-1]["dehumidifier_owned"]
    assert saved[0]["mold_rooms"] == [area]

    # Reload: a new coordinator with what was persisted, the unit still running.
    store.get_settings.return_value = {**store.get_settings.return_value, "dehumidifier_owned": saved}
    coordinator = _create_coordinator(hass, mock_config_entry)
    status = await cycle(68.0, 60)
    assert services() == [] and status["devices"][0]["requesting_rooms"] == [area]
    assert status["devices"][0]["start_reason"] == "mold"
    status = await cycle(66.0, 20 * 60)  # minimum run over, wall still above 65 %
    assert services() == []
    status = await cycle(65.0, 60)
    assert services() == ["turn_off"] and status["devices"][0]["stop_reason"] == "night"


@pytest.mark.asyncio
async def test_overload_sheds_the_only_running_mold_dehumidifier_within_its_minimum(
    hass, mock_config_entry, monkeypatch
):
    """Only the dehumidifier runs (mold cycle): a confirmed overload stops it at once, no restart in hold/min_off."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room["humidity_comfort_enabled"] = False
    area = room["area_id"]
    overload = [False]
    monkeypatch.setattr(coordinator._power_budget_manager, "overload_confirmed", lambda: overload[0])

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    def services():
        names = [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"]
        hass.services.async_call.reset_mock()
        return names

    async def cycle(seconds):
        clock[0] += seconds
        with (
            patch(
                "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 72.0)
            ),
            patch("custom_components.roommind.coordinator.async_send_mold_notification", AsyncMock()),
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]["devices"][0]

    unit("off")
    await cycle(0)
    assert services() == ["turn_on"]
    unit("on")
    room["dehumidifier"]["min_off_minutes"] = 5
    await cycle(30)
    store.get_settings.return_value = {
        **store.get_settings.return_value,
        "power_budget_enabled": True,
        "power_budget_max_watts": 3000,
    }
    room["dehumidifier"]["power_watts"] = 300
    overload[0] = True
    device = await cycle(60)  # 90 s into a 20 min mold run
    assert services() == ["turn_off"] and device["stop_reason"] == "power_shed"
    overload[0] = False
    unit("off")
    device = await cycle(30)
    assert services() == [] and device["reason"] == "power_shed"
    device = await cycle(280)  # hold over, min_off from the OFF seen 280 s ago
    assert services() == [] and device["reason"] == "min_off"


@pytest.mark.asyncio
async def test_overload_sheds_a_unit_ha_reports_on_before_the_coordinator_saw_it(hass, mock_config_entry, monkeypatch):
    """Only automatic load; HA reports it ON 30 s after the start, the overload is confirmed in that same cycle."""
    from unittest.mock import patch

    clock = [10_000.0]
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.monotonic", lambda: clock[0])
    monkeypatch.setattr("custom_components.roommind.managers.dehumidifier_manager.time", lambda: clock[0])
    settings = {"mold_prevention_enabled": True, "mold_prevention_sustained_minutes": 0}
    coordinator, store, room = setup_control(hass, mock_config_entry, mode="off", settings=settings)
    room["humidity_comfort_enabled"] = False
    area = room["area_id"]
    overload = [False]
    monkeypatch.setattr(coordinator._power_budget_manager, "overload_confirmed", lambda: overload[0])

    def unit(state):
        hass.states.get = MagicMock(
            side_effect=make_mock_states_get(
                temp="19.0", humidity="61", outdoor_temp="10", extra={"switch.dryer": (state, {})}
            )
        )

    async def cycle(seconds):
        clock[0] += seconds
        with (
            patch(
                "custom_components.roommind.managers.mold_manager.calculate_mold_risk", return_value=("warning", 72.0)
            ),
            patch("custom_components.roommind.coordinator.async_send_mold_notification", AsyncMock()),
        ):
            return (await coordinator._async_update_data())["rooms"][area]["dehumidifier"]["devices"][0]

    unit("off")
    await cycle(0)
    assert [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"] == ["turn_on"]
    hass.services.async_call.reset_mock()
    unit("on")
    store.get_settings.return_value = {**store.get_settings.return_value, "power_budget_enabled": True}
    overload[0] = True
    device = await cycle(30)
    assert [c.args[1] for c in hass.services.async_call.call_args_list if c.args[0] == "switch"] == ["turn_off"]
    assert device["stop_reason"] == "power_shed"


class _LaundryRig:
    """Real coordinator cycles every 30 s on a simulated clock; the unit answers RoomMind's commands at once."""

    WINDOW = "binary_sensor.window"

    def __init__(self, hass, entry, monkeypatch, **room):
        self.hass, self.entry = hass, entry
        self.now = 10_000.0
        module = "custom_components.roommind.managers.dehumidifier_manager"
        monkeypatch.setattr(f"{module}.monotonic", lambda: self.now)
        monkeypatch.setattr(f"{module}.time", lambda: self.now)
        monkeypatch.setattr("custom_components.roommind.managers.window_manager.time.time", lambda: self.now)
        self.coordinator, self.store, self.room = setup_control(hass, entry, mode="off")
        self.room.update(
            window_sensors=[self.WINDOW], window_open_delay=120, window_close_delay=180, humidity_comfort_enabled=False
        )
        self.room["dehumidifier"].update(min_run_minutes=20, min_off_minutes=10, **room)
        self.states = {}
        self.set("switch.dryer", "off")
        self.set(self.WINDOW, "off")
        base = make_mock_states_get(temp="20.0", humidity="60", outdoor_temp="10")
        hass.states.get = MagicMock(side_effect=lambda eid: self.states.get(eid) or base(eid))
        hass.services.async_call = AsyncMock(side_effect=self._service)
        self.commands = []

    def set(self, eid, state):
        if eid not in self.states or self.states[eid].state != state:
            self.states[eid] = SimpleNamespace(
                state=state, attributes={}, last_changed=datetime.fromtimestamp(self.now, UTC)
            )

    async def _service(self, domain, service, data, **_):
        if data.get("entity_id") == "switch.dryer":
            self.commands.append((service, self.now))
            self.set("switch.dryer", service.removeprefix("turn_"))

    async def cycle(self, seconds=30):
        self.now += seconds
        data = await self.coordinator._async_update_data()
        return data["rooms"][self.room["area_id"]]["dehumidifier"]["devices"][0]

    async def run_laundry(self, minutes=480):
        self.coordinator.async_request_refresh = AsyncMock()
        await self.cycle()
        self.now += 600  # the minimum off time after a start of RoomMind
        await self.coordinator.async_start_laundry("switch.dryer", minutes)
        await self.cycle()
        assert (await self.cycle())["start_reason"] == "laundry"
        assert [c for c, _ in self.commands] == ["turn_on"]
        self.commands.clear()

    def restart(self):
        """A reload or an HA restart: a new coordinator with the persisted settings only."""
        saved = {}
        for call in self.store.async_save_settings.call_args_list:
            saved |= deepcopy(call.args[0])
        self.store.get_settings.return_value = {**self.store.get_settings.return_value, **saved}
        self.coordinator = _create_coordinator(self.hass, self.entry)

    def until(self):
        return self.coordinator._dehumidifier_manager.laundry["switch.dryer"]["until"]


@pytest.fixture
def rig(hass, mock_config_entry, monkeypatch):
    return _LaundryRig(hass, mock_config_entry, monkeypatch)


@pytest.mark.asyncio
async def test_restart_with_the_window_sensor_unavailable_keeps_the_laundry_run(rig):
    """21/12, 17:37: sensor lost at the restart, back 12 s later; no OFF at 0 s, 90 s or 180 s."""
    await rig.run_laundry()
    rig.set(rig.WINDOW, "unavailable")
    rig.restart()
    device = await rig.cycle()
    start, until = rig.now, rig.until()
    reasons = [device["reason"]]
    # The poll is a hair under 30 s, so a pending OFF (60 s) lapses at the third one: 90 s.
    polls = [(29.9 * n, None) for n in range(1, 8)]
    events = [(12, (rig.WINDOW, "off")), (13, ("switch.dryer", "on")), (97, ("switch.dryer", "on"))]
    for at, event in sorted(polls + events, key=lambda item: item[0]):
        rig.now = start + at
        if event:
            rig.set(*event)
        else:
            reasons.append((await rig.cycle(0))["reason"])
    assert [(c, round(at - start)) for c, at in rig.commands] == []
    assert reasons == ["window_unknown"] + [None] * 7
    assert rig.until() == until


async def _open_window_stop(rig):
    """The window really opens during the laundry: the OFF comes after the 120 s open delay."""
    await rig.run_laundry()
    rig.set(rig.WINDOW, "on")
    opened = rig.now
    while not rig.commands:
        device = await rig.cycle()
    assert rig.commands == [("turn_off", opened + 150)]  # first seen open one poll later
    assert device["reason"] == device["stop_reason"] == "window_open"
    rig.commands.clear()


@pytest.mark.asyncio
async def test_open_window_stops_the_laundry_and_it_resumes_after_close_delay_and_minimum_off(rig):
    await _open_window_stop(rig)
    stopped = rig.now
    await rig.cycle()
    until = rig.until()
    rig.set(rig.WINDOW, "off")
    reasons = []
    while not rig.commands:
        reasons.append((await rig.cycle())["reason"])
    assert reasons == ["window_recovery"] * 6 + ["min_off"] * 13 + [None]
    assert rig.commands[0][0] == "turn_on" and rig.commands[0][1] - stopped >= 600
    assert rig.until() == until + 30 * len(reasons)  # the laundry time stood still


@pytest.mark.asyncio
@pytest.mark.parametrize("seen_off", [False, True])
@pytest.mark.parametrize("when", ["window_recovery", "min_off"])
async def test_manual_start_during_the_laundry_is_kept_and_does_not_extend_it(rig, when, seen_off):
    """Also when the unit goes off and on between two polls, and only until the laundry timer ends."""
    await _open_window_stop(rig)
    rig.set(rig.WINDOW, "off")
    if when == "min_off":
        rig.coordinator._dehumidifier_manager._windows = type(rig.coordinator._dehumidifier_manager._windows)()
    if seen_off:
        assert (await rig.cycle())["reason"] == when
    rig.now += 5
    rig.set("switch.dryer", "on")
    until = None
    for _ in range(20):
        device = await rig.cycle(25)
        assert device["reason"] == "manual_override" and device["start_reason"] == "manual"
        until = until or rig.until()
    assert rig.commands == [] and rig.until() == until
    rig.now = until
    await rig.cycle(0)
    assert [c for c, _ in rig.commands] == ["turn_off"]  # it was off before the laundry


@pytest.mark.asyncio
async def test_manual_off_after_a_manual_start_ends_the_laundry(rig):
    await _open_window_stop(rig)
    rig.set(rig.WINDOW, "off")
    rig.now += 5
    rig.set("switch.dryer", "on")
    await rig.cycle(25)
    rig.set("switch.dryer", "off")
    device = await rig.cycle()
    assert device["reason"] == "user_off" and device["laundry_until"] is None
    assert rig.commands == []


@pytest.mark.asyncio
async def test_manual_start_never_overrides_an_open_window_or_a_full_tank(rig):
    rig.room["dehumidifier"]["tank_full_entity"] = "binary_sensor.tank"
    rig.set("binary_sensor.tank", "off")
    await _open_window_stop(rig)
    rig.now += 5
    rig.set("switch.dryer", "on")
    assert (await rig.cycle(25))["reason"] == "window_open"
    assert [c for c, _ in rig.commands] == ["turn_off"]
    rig.set(rig.WINDOW, "off")
    rig.now += 5
    rig.set("switch.dryer", "on")
    rig.set("binary_sensor.tank", "on")
    device = await rig.cycle(25)
    assert device["reason"] == "tank_full" and not device["requested"]


@pytest.mark.asyncio
@pytest.mark.parametrize("back", ["off", "on"])
async def test_sensor_back_after_a_restart_is_reevaluated(rig, back):
    """unavailable -> unknown -> reading: closed goes on at once, open stops without the open delay."""
    await rig.run_laundry()
    rig.restart()
    for state in ("unavailable", "unknown"):
        rig.set(rig.WINDOW, state)
        assert (await rig.cycle())["reason"] == "window_unknown"
    assert rig.commands == []
    rig.set(rig.WINDOW, back)
    device = await rig.cycle()
    assert device["reason"] == (None if back == "off" else "window_open")
    assert [c for c, _ in rig.commands] == ([] if back == "off" else ["turn_off"])


@pytest.mark.asyncio
async def test_unknown_window_starts_nothing_until_the_grace_period_ends(rig):
    rig.set(rig.WINDOW, "unavailable")
    rig.room["dehumidifier"]["min_off_minutes"] = 0
    rig.coordinator.async_request_refresh = AsyncMock()
    await rig.cycle()
    await rig.coordinator.async_start_laundry("switch.dryer", 60)
    start = rig.now
    while not rig.commands:
        device = await rig.cycle()
        assert device["reason"] == (None if rig.commands else "window_unknown")
    # The rooms note the dropout after the dehumidifier ran in the first cycle.
    assert rig.commands == [("turn_on", start + 300)]


@pytest.mark.asyncio
async def test_sensor_dropout_without_a_restart_keeps_the_last_reading(rig):
    await rig.run_laundry()
    rig.set(rig.WINDOW, "unavailable")
    assert [(await rig.cycle())["reason"] for _ in range(12)] == [None] * 12
    assert rig.commands == []


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [True, False])
async def test_reloads_do_not_restart_the_unknown_window_grace_period(rig, running):
    """Sensor dead, a reload every 240 s: unknown ends 300 s after the dropout, and stays ended."""
    if running:
        await rig.run_laundry()
    else:
        rig.room["dehumidifier"]["min_off_minutes"] = 0
        rig.coordinator.async_request_refresh = AsyncMock()
        await rig.cycle()
        await rig.coordinator.async_start_laundry("switch.dryer", 480)
    rig.set(rig.WINDOW, "unavailable")
    rig.restart()
    reasons = {}
    for elapsed in range(0, 780, 30):
        if elapsed and elapsed % 240 == 0:
            rig.restart()
        reasons[elapsed] = (await rig.cycle())["reason"]
    assert {e for e, reason in reasons.items() if reason == "window_unknown"} == set(range(0, 300, 30))
    assert [c for c, _ in rig.commands] == ([] if running else ["turn_on"])


@pytest.mark.asyncio
async def test_a_reading_between_two_dropouts_starts_a_new_grace_period(rig):
    await rig.run_laundry()
    rig.set(rig.WINDOW, "unavailable")
    rig.restart()
    for _ in range(12):
        device = await rig.cycle()
    assert device["reason"] is None  # the first dropout is over the limit
    rig.set(rig.WINDOW, "off")
    await rig.cycle()
    rig.set(rig.WINDOW, "unavailable")
    rig.restart()
    assert [(await rig.cycle())["reason"] for _ in range(11)] == ["window_unknown"] * 10 + [None]
    assert rig.commands == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("humidity", "starts"), [("59.8", False), ("60.3", True)])
async def test_vacation_start_time_with_the_real_wall_estimate(rig, monkeypatch, humidity, starts):
    """Wall just below and above 68 % at 09:00, ten minutes after the boot: prevention itself is not asking yet."""
    rig.now = datetime(2026, 12, 27, 8, 0, tzinfo=UTC).timestamp()
    monkeypatch.setattr(
        "custom_components.roommind.managers.dehumidifier_manager.dt_util",
        SimpleNamespace(now=lambda: datetime.fromtimestamp(rig.now, UTC)),
    )
    base = make_mock_states_get(temp="20.0", humidity=humidity, outdoor_temp="10")
    rig.hass.states.get = MagicMock(side_effect=lambda eid: rig.states.get(eid) or base(eid))
    settings = rig.store.get_settings.return_value
    settings.update(mold_prevention_enabled=True, vacation_temp=16, vacation_until=4e9)
    rig.room["dehumidifier"].update(
        vacation_start_rh=68, vacation_stop_rh=65, vacation_max_minutes=120, vacation_times=["09:00", "18:00"]
    )
    await rig.cycle(2970)  # 08:49:30
    await rig.cycle(630)
    surface = rig.coordinator.rooms[rig.room["area_id"]]["mold_surface_rh"]
    assert (surface >= 68) is starts and abs(surface - 68) < 0.6
    assert [c for c, _ in rig.commands] == (["turn_on"] if starts else [])
    if starts:
        while rig.commands[-1][0] == "turn_on":
            await rig.cycle()
        assert rig.commands[-1][1] - rig.commands[0][1] == 3600
        assert rig.store.set_dehumidifier_data.call_args.args[0]["switch.dryer"]["cycle"]["slot"] == "2026-12-27 09:00"
