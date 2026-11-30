"""The roommind.suspend_device and roommind.resume_device actions."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .managers.device_hold_manager import MAX_HOLD_SECONDS

if TYPE_CHECKING:
    from .coordinator import RoomMindCoordinator

_NAME = vol.All(cv.slug, vol.Length(min=1, max=64))
_IDENTITY = {
    vol.Required("entity_id"): vol.All(cv.entity_id, cv.entity_domain("climate")),
    vol.Required("source"): _NAME,
    vol.Optional("reason", default="load_shedding"): _NAME,
}
SUSPEND_SCHEMA = vol.Schema(
    {
        **_IDENTITY,
        vol.Optional("min_duration", default=timedelta(0)): cv.positive_time_period,
        vol.Optional("expires_in", default=timedelta(hours=1)): vol.All(
            cv.positive_time_period,
            vol.Range(min=timedelta(minutes=5), max=timedelta(seconds=MAX_HOLD_SECONDS)),
        ),
        vol.Optional("urgent", default=False): cv.boolean,
        vol.Optional("allow_fallback", default=False): cv.boolean,
    }
)
RESUME_SCHEMA = vol.Schema(_IDENTITY)


def async_register_device_hold_services(hass: HomeAssistant) -> None:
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

    async def _suspend(call: ServiceCall) -> dict[str, Any]:
        coordinator = await _coordinator(call)
        data = call.data
        if data["min_duration"] > data["expires_in"]:
            raise ServiceValidationError("min_duration cannot be longer than expires_in")
        return await coordinator.async_suspend_device(
            data["entity_id"],
            data["source"],
            data["reason"],
            min_duration=data["min_duration"].total_seconds(),
            expires_in=data["expires_in"].total_seconds(),
            urgent=data["urgent"],
            allow_fallback=data["allow_fallback"],
        )

    async def _resume(call: ServiceCall) -> dict[str, Any]:
        coordinator = await _coordinator(call)
        return await coordinator.async_resume_device(call.data["entity_id"], call.data["source"], call.data["reason"])

    hass.services.async_register(
        DOMAIN, "suspend_device", _suspend, schema=SUSPEND_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, "resume_device", _resume, schema=RESUME_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
