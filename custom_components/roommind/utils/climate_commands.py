"""The one place that sends climate commands to room devices.

A held device accepts only "off". The check runs right before each command, so a
hold also stops a control cycle that was already under way when it was set.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_held: set[str] = set()


def set_held_devices(entity_ids: Iterable[str]) -> None:
    """Replace the held devices (owned by DeviceHoldManager)."""
    _held.clear()
    _held.update(entity_ids)


def is_held(entity_id: str) -> bool:
    """Whether an external hold keeps this device off."""
    return entity_id in _held


async def async_climate_call(hass: HomeAssistant, service: str, data: dict[str, Any], **kwargs: Any) -> bool:
    """Call a climate service. Returns False when a hold blocked it; service errors propagate."""
    entity_id = data.get("entity_id")
    turns_off = service == "set_hvac_mode" and data.get("hvac_mode") == "off"
    if isinstance(entity_id, str) and is_held(entity_id) and not turns_off:
        _LOGGER.debug("climate.%s not sent to '%s': the device is on hold", service, entity_id)
        return False
    await hass.services.async_call("climate", service, data, **kwargs)
    return True
