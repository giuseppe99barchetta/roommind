"""The learned models are written on shutdown and unload, not only every 15 minutes (audit item 3)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.const import DOMAIN
from custom_components.roommind.coordinator import RoomMindCoordinator


def _owner():
    store = MagicMock()
    store.async_save_thermal_data = AsyncMock()
    return SimpleNamespace(
        hass=SimpleNamespace(data={DOMAIN: {"store": store}}),
        _dehumidifier_manager=SimpleNamespace(learned={"humidifier.dry": 1.5}, dirty=True),
        _model_manager=SimpleNamespace(to_dict=lambda: {"studio": {"x": [20.0]}}),
        _thermal_save_count=7,
    )


@pytest.mark.asyncio
async def test_save_model_writes_models_and_settings_in_one_write_and_keeps_the_schedule():
    owner = _owner()
    store = owner.hass.data[DOMAIN]["store"]

    await RoomMindCoordinator.async_save_model(owner, {"boost_applied_at": {"studio": 3}})

    store.set_dehumidifier_data.assert_called_once_with({"humidifier.dry": 1.5})
    store.async_save_thermal_data.assert_awaited_once_with(
        {"studio": {"x": [20.0]}}, {"boost_applied_at": {"studio": 3}}
    )
    # The periodic flushes gated on this counter, and a newer dehumidifier change, stay pending
    assert owner._thermal_save_count == 7
    assert owner._dehumidifier_manager.dirty is True


@pytest.mark.asyncio
async def test_save_on_stop_saves_statistics_and_models_and_never_raises():
    owner = SimpleNamespace(async_save_statistics=AsyncMock(), async_save_model=AsyncMock())
    await RoomMindCoordinator.async_save_on_stop(owner, None)
    owner.async_save_statistics.assert_awaited_once()
    owner.async_save_model.assert_awaited_once_with()

    owner.async_save_model = AsyncMock(side_effect=OSError("disk"))
    await RoomMindCoordinator.async_save_on_stop(owner)  # shutdown must go on


def test_final_write_listener_saves_the_models():
    import inspect

    from custom_components import roommind

    source = inspect.getsource(roommind.async_setup_entry)
    assert "EVENT_HOMEASSISTANT_FINAL_WRITE, coordinator.async_save_on_stop" in source
