"""External device holds: identity, time rules, persistence and the command gate."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.managers.device_hold_manager import MAX_HOLD_SECONDS, DeviceHoldManager
from custom_components.roommind.utils.climate_commands import async_climate_call, is_held

AC = "climate.ac"
OTHER = "climate.other"
T0 = 1_800_000_000.0


def suspend(manager, entity_id=AC, source="ha", reason="load_shedding", now=T0, **kwargs):
    options = {
        "min_duration": 300.0,
        "expires_in": 3600.0,
        "urgent": False,
        "allow_fallback": False,
        "heat_source": "secondary",
        **kwargs,
    }
    return manager.suspend(entity_id, source, reason, now=now, **options)


def release(manager, now=T0 + 600, source="ha", reason="load_shedding"):
    return manager.release(AC, source, reason, now)


def test_suspending_holds_only_the_named_device():
    manager = DeviceHoldManager()
    assert suspend(manager) is True
    assert is_held(AC)
    assert not is_held(OTHER)


def test_renewing_never_shortens_a_hold_or_relaxes_it():
    manager = DeviceHoldManager()
    suspend(manager, min_duration=600.0, expires_in=7200.0, urgent=True)
    assert suspend(manager, now=T0 + 60, min_duration=0.0, expires_in=300.0, allow_fallback=True) is False
    [hold] = manager.holds(AC)
    assert (hold.created_at, hold.min_until, hold.expires_at) == (T0, T0 + 600, T0 + 7200)
    assert hold.urgent is True
    assert hold.allow_fallback is False
    suspend(manager, now=T0 + 7000)
    assert manager.holds(AC)[0].expires_at == T0 + 7000 + 3600


def test_releasing_one_hold_keeps_the_others():
    manager = DeviceHoldManager()
    suspend(manager)
    suspend(manager, source="solar", reason="peak_price")
    assert release(manager) == "released"
    assert is_held(AC)
    assert [(h.source, h.reason) for h in manager.holds(AC)] == [("solar", "peak_price")]
    assert release(manager) == "not_found"
    assert release(manager, source="solar", reason="peak_price") == "released"
    assert not is_held(AC)


def test_early_release_waits_for_the_minimum_duration():
    manager = DeviceHoldManager()
    suspend(manager)
    assert release(manager, now=T0 + 60) == "pending"
    assert manager.expire(T0 + 299) is False
    assert is_held(AC)
    assert manager.expire(T0 + 300) is True
    assert not is_held(AC)


def test_suspending_again_cancels_a_pending_release():
    manager = DeviceHoldManager()
    suspend(manager)
    release(manager, now=T0 + 60)
    suspend(manager, now=T0 + 90)
    assert manager.expire(T0 + 400) is False
    assert is_held(AC)


def test_holds_expire_at_the_deadline():
    manager = DeviceHoldManager()
    suspend(manager)
    assert manager.expire(T0 + 3599) is False
    assert manager.expire(T0 + 3600) is True
    assert not is_held(AC)


def test_fallback_needs_every_hold_to_allow_it():
    manager = DeviceHoldManager()
    assert not manager.fallback_allowed(AC)
    suspend(manager, allow_fallback=True)
    assert manager.fallback_allowed(AC)
    suspend(manager, source="solar", allow_fallback=False)
    assert not manager.fallback_allowed(AC)


def test_state_survives_a_restart_including_a_pending_release():
    manager = DeviceHoldManager()
    suspend(manager, urgent=True)
    release(manager, now=T0 + 60)
    data = manager.dump()
    restored = DeviceHoldManager()
    assert not is_held(AC)
    restored.load(data, T0 + 120)
    assert is_held(AC)
    assert restored.dump() == data
    assert restored.expire(T0 + 300) is True


def test_loading_never_replaces_a_newer_hold():
    manager = DeviceHoldManager()
    suspend(manager)
    data = manager.dump()
    other = DeviceHoldManager()
    suspend(other, now=T0 + 500)
    suspend(other, OTHER, now=T0 + 500)
    other.load(data, T0 + 500)
    assert other.holds(AC)[0].renewed_at == T0 + 500
    assert is_held(OTHER)


def test_an_expired_hold_still_blocks_until_it_is_evaluated():
    manager = DeviceHoldManager()
    suspend(manager)
    data = manager.dump()
    restored = DeviceHoldManager()
    restored.load(data, T0 + 90_000)
    assert is_held(AC)
    assert restored.expire(T0 + 90_000) is True


@pytest.mark.parametrize("broken", [None, "soon", float("nan"), float("inf"), True, -1])
@pytest.mark.parametrize("field", ["created_at", "renewed_at", "min_until", "expires_at"])
def test_invalid_times_stay_blocked_but_never_longer_than_a_day(field, broken):
    manager = DeviceHoldManager()
    suspend(manager)
    [data] = manager.dump()
    restored = DeviceHoldManager()
    restored.load([{**data, field: broken}], T0)
    assert is_held(AC)
    assert restored.expire(T0 + MAX_HOLD_SECONDS - 1) is False
    assert restored.expire(T0 + MAX_HOLD_SECONDS) is True


@pytest.mark.parametrize("data", [None, "x", {}, [None], [{}], [{"entity_id": 3, "source": "a", "reason": "b"}]])
def test_entries_without_an_identity_are_skipped(data):
    manager = DeviceHoldManager()
    manager.load(data, T0)
    assert manager.dump() == []


def test_a_clock_set_back_cannot_extend_a_hold():
    manager = DeviceHoldManager()
    suspend(manager)
    earlier = T0 - 1_000_000
    assert manager.expire(earlier) is False
    [hold] = manager.holds(AC)
    assert hold.min_until == earlier + 300
    assert hold.expires_at == earlier + 3600
    assert manager.expire(earlier + 3600) is True


def test_a_far_future_deadline_is_limited():
    manager = DeviceHoldManager()
    suspend(manager)
    [data] = manager.dump()
    restored = DeviceHoldManager()
    restored.load([{**data, "expires_at": T0 + 10 * MAX_HOLD_SECONDS}], T0)
    assert restored.holds(AC)[0].expires_at == T0 + MAX_HOLD_SECONDS


def test_prune_forgets_removed_devices():
    manager = DeviceHoldManager()
    suspend(manager)
    suspend(manager, OTHER)
    assert manager.prune({AC}) is True
    assert manager.prune({AC}) is False
    assert is_held(AC)
    assert not is_held(OTHER)


def test_undoing_a_release_never_drops_a_newer_hold():
    manager = DeviceHoldManager()
    suspend(manager)
    before = manager.snapshot()
    release(manager)
    suspend(manager, source="solar", now=T0 + 601)
    manager.restore(before)
    assert {h.source for h in manager.holds(AC)} == {"ha", "solar"}


def test_undoing_a_pending_release_respects_a_renewal():
    manager = DeviceHoldManager()
    suspend(manager)
    before = manager.snapshot()
    release(manager, now=T0 + 60)
    manager.restore(before)
    assert manager.holds(AC)[0].release_requested is False
    before = manager.snapshot()
    suspend(manager, now=T0 + 90, expires_in=7200.0)
    manager.restore(before)
    assert manager.holds(AC)[0].expires_at == T0 + 90 + 7200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "data"),
    [
        *[("set_hvac_mode", {"hvac_mode": m}) for m in ("heat", "cool", "dry", "auto", "heat_cool", "fan_only")],
        ("set_temperature", {"temperature": 21}),
        ("set_temperature", {"temperature": 21, "hvac_mode": "off"}),
        ("set_fan_mode", {"fan_mode": "low"}),
        ("set_swing_mode", {"swing_mode": "off"}),
        ("turn_on", {}),
    ],
)
async def test_the_gate_blocks_everything_but_off(service, data):
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    suspend(DeviceHoldManager())
    assert await async_climate_call(hass, service, {"entity_id": AC, **data}, blocking=True) is False
    hass.services.async_call.assert_not_awaited()
    assert await async_climate_call(hass, service, {"entity_id": OTHER, **data}, blocking=True) is True
    hass.services.async_call.assert_awaited_once_with("climate", service, {"entity_id": OTHER, **data}, blocking=True)


@pytest.mark.asyncio
async def test_the_gate_always_lets_off_through():
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    suspend(DeviceHoldManager())
    assert await async_climate_call(hass, "set_hvac_mode", {"entity_id": AC, "hvac_mode": "off"}) is True
    hass.services.async_call.assert_awaited_once()
