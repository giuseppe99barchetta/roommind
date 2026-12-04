"""Tests for config-entry unload (panel cleanup)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind import async_unload_entry
from custom_components.roommind.const import DOMAIN


def _hass(entries):
    hass = MagicMock()
    coordinator = MagicMock(async_save_on_stop=AsyncMock())
    hass.data = {DOMAIN: {"store": MagicMock(), "panel_registered": True, "coordinator": coordinator}}
    for entry in entries:
        hass.data[DOMAIN][entry.entry_id] = coordinator
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_entries = MagicMock(return_value=entries)
    return hass


@pytest.mark.asyncio
async def test_unload_last_entry_removes_panel():
    """The store/flags in hass.data must not keep the panel registered (A13)."""
    entry = MagicMock(entry_id="e1")
    hass = _hass([entry])

    with patch("custom_components.roommind.async_remove_panel") as remove:
        assert await async_unload_entry(hass, entry)

    remove.assert_called_once_with(hass, "roommind")
    assert "panel_registered" not in hass.data[DOMAIN]


@pytest.mark.asyncio
async def test_unload_keeps_panel_while_another_entry_is_loaded():
    entry, other = MagicMock(entry_id="e1"), MagicMock(entry_id="e2")
    hass = _hass([entry, other])

    with patch("custom_components.roommind.async_remove_panel") as remove:
        assert await async_unload_entry(hass, entry)

    remove.assert_not_called()
    assert hass.data[DOMAIN]["panel_registered"] is True


@pytest.mark.asyncio
async def test_unload_saves_the_statistics_and_the_models():
    entry = MagicMock(entry_id="e1")
    hass = _hass([entry])
    coordinator = hass.data[DOMAIN]["coordinator"]
    coordinator.async_save_statistics = AsyncMock()

    with patch("custom_components.roommind.async_remove_panel"):
        assert await async_unload_entry(hass, entry)

    coordinator.async_save_on_stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_final_write_registers_the_save_of_statistics_and_models():
    """Setup listens for FINAL_WRITE with the save that also writes the learned models (audit item 3)."""
    from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE

    from custom_components.roommind import async_setup_entry

    hass = MagicMock()
    hass.data = {DOMAIN: {"store": MagicMock()}}
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    coordinator = MagicMock(async_config_entry_first_refresh=AsyncMock(), async_save_on_stop=AsyncMock())
    entry = MagicMock(entry_id="e1")
    with (
        patch("custom_components.roommind.RoomMindCoordinator", return_value=coordinator),
        patch("custom_components.roommind.async_track_area_changes"),
        patch("custom_components.roommind.async_track_homekit_calls"),
        patch("custom_components.roommind._async_register_panel", AsyncMock()),
        patch("custom_components.roommind._async_register_card", AsyncMock()),
        patch("custom_components.roommind._async_check_version_mismatch", AsyncMock()),
    ):
        assert await async_setup_entry(hass, entry)

    callbacks = [
        c.args[1] for c in hass.bus.async_listen.call_args_list if c.args[0] == EVENT_HOMEASSISTANT_FINAL_WRITE
    ]
    assert len(callbacks) == 1
    await callbacks[0](None)
    coordinator.async_save_on_stop.assert_awaited_once()
