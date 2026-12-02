"""The roommind.set_heat_source action: a person's heat source choice for the house or a room."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .utils.heat_source_choice import FOLLOW_HOUSE, MODES

if TYPE_CHECKING:
    from .coordinator import RoomMindCoordinator

SET_SCHEMA = vol.Schema(
    {
        vol.Required("mode"): vol.In([*MODES, FOLLOW_HOUSE]),
        vol.Optional("area_id"): cv.string,
        # Missing: the default time from the settings; 0: until it is changed
        vol.Optional("duration"): vol.All(cv.time_period, vol.Range(min=timedelta(0), max=timedelta(days=7))),
    }
)


def async_register_heat_source_services(hass: HomeAssistant) -> None:
    """Register the action once. It needs a loaded RoomMind entry to work."""

    async def _set(call: ServiceCall) -> dict[str, Any]:
        coordinator: RoomMindCoordinator | None = hass.data.get(DOMAIN, {}).get("coordinator")
        if coordinator is None:
            raise ServiceValidationError("RoomMind is not loaded")
        duration = call.data.get("duration")
        return await coordinator.async_set_heat_source(
            call.data["mode"],
            call.data.get("area_id"),
            None if duration is None else duration.total_seconds() / 60,
        )

    hass.services.async_register(
        DOMAIN, "set_heat_source", _set, schema=SET_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
