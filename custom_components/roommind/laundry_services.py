"""The roommind.start_laundry and roommind.stop_laundry actions."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import RoomMindCoordinator

_ENTITY = vol.All(cv.entity_id, cv.entity_domain(("humidifier", "switch")))
START_SCHEMA = vol.Schema(
    {
        vol.Required("entity_id"): _ENTITY,
        # Missing: the device's configured laundry duration. On a running laundry it extends the run.
        vol.Optional("duration"): vol.All(
            cv.positive_time_period, vol.Range(min=timedelta(minutes=1), max=timedelta(hours=24))
        ),
    }
)
STOP_SCHEMA = vol.Schema({vol.Required("entity_id"): _ENTITY})


def async_register_laundry_services(hass: HomeAssistant) -> None:
    """Register the actions once. They need a loaded RoomMind entry to work."""

    async def _coordinator(call: ServiceCall) -> RoomMindCoordinator:
        entity_id = call.data["entity_id"]
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context, entity_id=entity_id, permission=POLICY_CONTROL)
            if not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise Unauthorized(context=call.context, entity_id=entity_id, permission=POLICY_CONTROL)
        coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
        if coordinator is None:
            raise ServiceValidationError("RoomMind is not loaded")
        return coordinator

    async def _start(call: ServiceCall) -> dict[str, Any]:
        coordinator = await _coordinator(call)
        duration = call.data.get("duration")
        return await coordinator.async_start_laundry(
            call.data["entity_id"], None if duration is None else duration.total_seconds() / 60
        )

    async def _stop(call: ServiceCall) -> dict[str, Any]:
        coordinator = await _coordinator(call)
        return await coordinator.async_stop_laundry(call.data["entity_id"])

    hass.services.async_register(
        DOMAIN, "start_laundry", _start, schema=START_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, "stop_laundry", _stop, schema=STOP_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
