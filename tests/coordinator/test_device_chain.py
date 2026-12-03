"""Per-device diagnostics: requested, held back, sent, reported, delivering."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.roommind.managers.heat_source_orchestrator import DeviceCommand, HeatSourcePlan
from custom_components.roommind.utils import climate_commands

from .conftest import _create_coordinator

AC, AC2, TRV = "climate.ac", "climate.ac2", "climate.trv"
ROOM = {
    "devices": [
        {"entity_id": AC, "type": "ac"},
        {"entity_id": AC2, "type": "ac"},
        {"entity_id": TRV, "type": "trv"},
        {"entity_id": "humidifier.d", "type": "dehumidifier"},
    ]
}


def _plan(**active: bool) -> HeatSourcePlan:
    return HeatSourcePlan(
        commands=[
            DeviceCommand(eid, "primary", "thermostat" if eid == TRV else "ac", on, 1.0, "x")
            for eid, on in {
                AC: active.get("ac", True),
                AC2: active.get("ac2", True),
                TRV: active.get("trv", True),
            }.items()
        ],
        active_sources="both",
        reason="x",
    )


def _chain(
    hass, mock_config_entry, states, *, mode="heating", plan=None, waits=(), parked=frozenset(), powers=None, held=()
):
    coordinator = _create_coordinator(hass, mock_config_entry)
    climate_commands.set_held_devices(set(held))  # after the coordinator, whose hold manager resets them
    hass.states.get.side_effect = states.get
    with patch.object(coordinator._energy_manager, "read_power_breakdown", return_value=(0, 0, powers or {})):
        chain = coordinator._device_chain(ROOM, mode, plan, list(waits), set(parked))
    return {entry["entity_id"]: entry for entry in chain}


def _state(state, **attributes):
    return SimpleNamespace(state=state, attributes=attributes)


def test_no_climate_devices_is_an_empty_list(hass, mock_config_entry):
    coordinator = _create_coordinator(hass, mock_config_entry)
    assert (
        coordinator._device_chain(
            {"devices": [{"entity_id": "humidifier.d", "type": "dehumidifier"}]}, "heating", None, [], set()
        )
        == []
    )


def test_waits_follow_the_order_and_only_for_a_requested_device(hass, mock_config_entry):
    chain = _chain(
        hass,
        mock_config_entry,
        {},
        plan=_plan(),
        waits=[("power_budget", {AC, AC2}), ("start_margin", {AC}), ("boiler_waiting", {TRV})],
        held={AC2},
    )
    assert chain[AC]["wait"] == "power_budget"
    assert chain[AC2]["wait"] == "device_hold"
    assert chain[TRV]["wait"] == "boiler_waiting"
    assert "humidifier.d" not in chain
    # The start margin is named before the compressor, which also lists margin ACs
    only_margin = _chain(
        hass, mock_config_entry, {}, plan=_plan(), waits=[("start_margin", {AC}), ("compressor", {AC})]
    )
    assert only_margin[AC]["wait"] == "start_margin"
    # An idle device is not waiting for anything, except a strategy that parked it
    idle = _chain(
        hass, mock_config_entry, {}, plan=_plan(ac=False, trv=False), waits=[("power_budget", {AC})], parked={TRV}
    )
    assert idle[AC]["requested"] == "idle" and idle[AC]["wait"] is None
    assert idle[TRV]["wait"] == "strategy_parked"


def test_requested_follows_the_room_mode(hass, mock_config_entry):
    cooling = _chain(hass, mock_config_entry, {}, mode="cooling")
    assert (cooling[AC]["requested"], cooling[TRV]["requested"]) == ("cool", "idle")
    heating = _chain(hass, mock_config_entry, {}, mode="heating")
    assert heating[TRV]["requested"] == "heat"  # no plan: every device heats
    ROOM["room_hvac_mode"] = "dry"
    try:
        dry = _chain(hass, mock_config_entry, {}, mode="idle")
    finally:
        del ROOM["room_hvac_mode"]
    assert (dry[AC]["requested"], dry[TRV]["requested"]) == ("dry", "idle")


@pytest.mark.parametrize(
    ("mode", "window", "force", "expected"),
    [
        ("dry", True, False, "idle"),
        ("fan_only", True, False, "fan_only"),
        ("fan_only", False, True, "idle"),
        ("fan_only_no_keep", True, False, "idle"),
    ],
)
def test_a_window_or_a_forced_stop_pauses_the_auxiliary_mode(hass, mock_config_entry, mode, window, force, expected):
    coordinator = _create_coordinator(hass, mock_config_entry)
    hass.states.get.side_effect = {}.get
    room = {**ROOM, "room_hvac_mode": mode.removesuffix("_no_keep")}
    if mode.endswith("_no_keep"):
        room["keep_fan_only_on_window_open"] = False
    with patch.object(coordinator._energy_manager, "read_power_breakdown", return_value=(0, 0, {})):
        chain = coordinator._device_chain(room, "idle", None, [], set(), force_off=force, window_open=window)
    assert chain[0]["requested"] == expected


def test_reported_and_delivering(hass, mock_config_entry):
    states = {
        AC: _state("heat", temperature=24),  # Hisense: no hvac_action
        AC2: _state("heat", hvac_action="fan", temperature=24),
        TRV: _state("heat", hvac_action="heating", temperature=22),
    }
    chain = _chain(hass, mock_config_entry, states, powers={AC: 650})
    assert chain[AC]["reported"] == {"state": "heat", "hvac_action": None, "setpoint": 24}
    assert chain[AC]["delivering"] is True
    assert chain[AC2]["delivering"] is False
    assert chain[TRV]["delivering"] is True
    assert _chain(hass, mock_config_entry, states, powers={AC: 40})[AC]["delivering"] is False
    assert _chain(hass, mock_config_entry, states)[AC]["delivering"] is None  # no reading: unknown
    gone = _chain(hass, mock_config_entry, {AC: _state("unavailable")})
    assert gone[AC]["reported"] is None and gone[AC]["delivering"] is None
    assert _chain(hass, mock_config_entry, {AC: _state("off")})[AC]["delivering"] is False
    # What the device does counts, whatever RoomMind asked: a held AC that still heats runs
    held = _chain(hass, mock_config_entry, {AC: _state("heat", hvac_action="heating")}, mode="idle", held={AC})
    assert (held[AC]["requested"], held[AC]["wait"], held[AC]["delivering"]) == ("idle", "device_hold", True)
    for state, action in (("dry", "drying"), ("fan_only", "fan")):
        assert _chain(hass, mock_config_entry, {AC: _state(state, hvac_action=action)}, mode="idle")[AC]["delivering"]
    assert _chain(hass, mock_config_entry, {AC: _state("heat", hvac_action="defrosting")})[AC]["delivering"] is False
    # Only the fan blows in heat mode: no heat comes out
    assert _chain(hass, mock_config_entry, {AC: _state("heat", hvac_action="fan")})[AC]["delivering"] is False


@pytest.mark.asyncio
async def test_sent_is_the_last_command(hass, mock_config_entry):
    hass.data = {}
    from unittest.mock import AsyncMock

    hass.services.async_call = AsyncMock()
    await climate_commands.async_climate_call(hass, "set_temperature", {"entity_id": AC, "temperature": 23})
    assert _chain(hass, mock_config_entry, {})[AC]["sent"]["value"] == 23
