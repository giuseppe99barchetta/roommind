"""The one place that sends climate commands to room devices.

A held device accepts only "off". The check runs right before each command, so a
hold also stops a control cycle that was already under way when it was set.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from time import monotonic, time
from typing import Any

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_held: set[str] = set()
_activated: dict[str, float] = {}
# The last command each device got: {service, value, sent_at, changed_at} (epoch seconds), for diagnostics
_sent: dict[str, dict[str, Any]] = {}
_VALUE_KEYS = ("hvac_mode", "temperature", "fan_mode", "swing_mode", "swing_horizontal_mode", "preset_mode")
# Asked right before a command that can start a device: (service, data) -> send it?
START_GATE = "start_gate"


def set_held_devices(entity_ids: Iterable[str]) -> None:
    """Replace the held devices (owned by DeviceHoldManager)."""
    _held.clear()
    _held.update(entity_ids)


def is_held(entity_id: str) -> bool:
    """Whether an external hold keeps this device off."""
    return entity_id in _held


def last_sent(entity_id: str) -> dict[str, Any] | None:
    """The last command RoomMind sent to a device since start, or None."""
    return _sent.get(entity_id)


def clear_sent() -> None:
    """Forget the sent commands (unload, tests)."""
    _sent.clear()


def _record_sent(entity_id: str, service: str, data: dict[str, Any]) -> None:
    value: Any = next((data[key] for key in _VALUE_KEYS if key in data), None)
    if value is None and "target_temp_low" in data:
        value = f"{data.get('target_temp_low')}–{data.get('target_temp_high')}"
    now = time()
    previous = _sent.get(entity_id)
    same = previous is not None and previous["service"] == service and previous["value"] == value
    _sent[entity_id] = {
        "service": service,
        "value": value,
        "sent_at": now,
        "changed_at": previous["changed_at"] if same and previous else now,
    }


def activated_since(entity_id: str, moment: float) -> bool:
    """Whether a command that can start this device was sent at or after a monotonic time."""
    return _activated.get(entity_id, -1.0) >= moment


async def async_climate_call(hass: HomeAssistant, service: str, data: dict[str, Any], **kwargs: Any) -> bool:
    """Call a climate service. Returns False when a hold blocked it; service errors propagate."""
    entity_id = data.get("entity_id")
    turns_off = service == "set_hvac_mode" and data.get("hvac_mode") == "off"
    if isinstance(entity_id, str) and is_held(entity_id) and not turns_off:
        _LOGGER.debug("climate.%s not sent to '%s': the device is on hold", service, entity_id)
        return False
    domain_data = hass.data.get("roommind") if isinstance(getattr(hass, "data", None), dict) else None
    gate: Callable[[str, dict[str, Any]], bool] | None = (
        domain_data.get(START_GATE) if isinstance(domain_data, dict) else None
    )
    if isinstance(entity_id, str) and gate is not None and not gate(service, data):
        _LOGGER.debug("climate.%s not sent to '%s': its start is not admitted now", service, entity_id)
        return False
    if isinstance(entity_id, str) and data.get("hvac_mode") not in (None, "off", "fan_only"):
        # Before the call: it can be slow, or fail after the device got the command
        _activated[entity_id] = monotonic()
    await hass.services.async_call("climate", service, data, **kwargs)
    if isinstance(entity_id, str):
        _record_sent(entity_id, service, data)
    return True
