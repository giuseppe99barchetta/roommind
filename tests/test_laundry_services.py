"""roommind.start_laundry and roommind.stop_laundry: input, permissions, response."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized

from custom_components.roommind.laundry_services import async_register_laundry_services

DRYER = "humidifier.dryer"


@pytest.fixture
def services(hass):
    hass.data = {"roommind": {"coordinator": MagicMock()}}
    coordinator = hass.data["roommind"]["coordinator"]
    coordinator.async_start_laundry = AsyncMock(return_value={"until": "x"})
    coordinator.async_stop_laundry = AsyncMock(return_value={"stopped": True})
    async_register_laundry_services(hass)
    return {c.args[1]: (c.args[2], c.kwargs["schema"], c.kwargs) for c in hass.services.async_register.call_args_list}


async def call(services, name, data, user_id=None):
    handler, schema, _ = services[name]
    return await handler(SimpleNamespace(data=schema(data), context=SimpleNamespace(user_id=user_id)))


def test_services_registered_with_optional_response(services):
    assert set(services) == {"start_laundry", "stop_laundry"}
    assert all(kwargs["supports_response"] is SupportsResponse.OPTIONAL for _, _, kwargs in services.values())


@pytest.mark.asyncio
async def test_start_passes_minutes_or_default(hass, services):
    coordinator = hass.data["roommind"]["coordinator"]
    await call(services, "start_laundry", {"entity_id": DRYER, "duration": timedelta(hours=2)})
    coordinator.async_start_laundry.assert_awaited_with(DRYER, 120.0)
    await call(services, "start_laundry", {"entity_id": "switch.dryer"})
    coordinator.async_start_laundry.assert_awaited_with("switch.dryer", None)
    assert await call(services, "stop_laundry", {"entity_id": DRYER}) == {"stopped": True}


@pytest.mark.parametrize("data", [{"entity_id": "climate.ac"}, {"entity_id": DRYER, "duration": timedelta(days=2)}])
def test_schema_rejects_wrong_input(services, data):
    with pytest.raises(vol.Invalid):
        services["start_laundry"][1](data)


@pytest.mark.asyncio
async def test_user_without_control_permission_is_refused(hass, services):
    user = MagicMock()
    user.permissions.check_entity.return_value = False
    hass.auth.async_get_user = AsyncMock(return_value=user)
    with pytest.raises(Unauthorized):
        await call(services, "start_laundry", {"entity_id": DRYER}, user_id="u")


@pytest.mark.asyncio
async def test_not_loaded(hass, services):
    hass.data = {}
    with pytest.raises(ServiceValidationError):
        await call(services, "stop_laundry", {"entity_id": DRYER})
