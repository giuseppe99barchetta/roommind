"""The last command sent to each device, for diagnostics."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.utils import climate_commands
from custom_components.roommind.utils.climate_commands import async_climate_call, last_sent, set_held_devices

AC = "climate.ac"


def _hass(fail: bool = False):
    hass = MagicMock()
    hass.data = {}
    hass.services.async_call = AsyncMock(side_effect=RuntimeError("down") if fail else None)
    return hass


@pytest.mark.asyncio
async def test_records_the_value_and_keeps_the_time_of_the_last_change():
    hass = _hass()
    with patch.object(climate_commands, "time", side_effect=[100.0, 200.0, 300.0]):
        await async_climate_call(hass, "set_temperature", {"entity_id": AC, "temperature": 21})
        await async_climate_call(hass, "set_temperature", {"entity_id": AC, "temperature": 21})
        assert last_sent(AC) == {"service": "set_temperature", "value": 21, "sent_at": 200.0, "changed_at": 100.0}
        await async_climate_call(hass, "set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"})
    assert last_sent(AC) == {"service": "set_hvac_mode", "value": "heat", "sent_at": 300.0, "changed_at": 300.0}


@pytest.mark.asyncio
async def test_a_setpoint_sent_with_its_mode_records_the_setpoint():
    hass = _hass()
    with patch.object(climate_commands, "time", side_effect=[100.0, 200.0]):
        await async_climate_call(hass, "set_temperature", {"entity_id": AC, "temperature": 21, "hvac_mode": "heat"})
        await async_climate_call(hass, "set_temperature", {"entity_id": AC, "temperature": 22, "hvac_mode": "heat"})
    assert last_sent(AC) == {"service": "set_temperature", "value": 22, "sent_at": 200.0, "changed_at": 200.0}


@pytest.mark.asyncio
async def test_a_range_setpoint_is_one_value():
    await async_climate_call(
        _hass(), "set_temperature", {"entity_id": AC, "target_temp_low": 20, "target_temp_high": 24}
    )
    assert last_sent(AC)["value"] == "20–24"


@pytest.mark.asyncio
async def test_held_gated_or_failed_calls_are_not_recorded():
    set_held_devices({AC})
    assert not await async_climate_call(_hass(), "set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"})
    set_held_devices(set())
    gated = _hass()
    gated.data = {"roommind": {climate_commands.START_GATE: lambda service, data: False}}
    assert not await async_climate_call(gated, "set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"})
    with pytest.raises(RuntimeError):
        await async_climate_call(_hass(fail=True), "set_hvac_mode", {"entity_id": AC, "hvac_mode": "heat"})
    assert last_sent(AC) is None
