"""RoomMind – Holistic room climate management for Home Assistant."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path

from homeassistant.components.frontend import (
    add_extra_js_url,
    async_register_built_in_panel,
    async_remove_panel,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS, VERSION
from .control.direct_valve import async_release_all_valves, clear_valve_cache
from .coordinator import RoomMindCoordinator
from .device_hold_services import async_register_device_hold_services
from .heat_source_services import async_register_heat_source_services
from .laundry_services import async_register_laundry_services
from .store import RoomMindStore
from .utils.area_utils import rooms_with_area
from .utils.climate_commands import clear_sent
from .utils.device_utils import configured_valves, get_all_entity_ids
from .websocket_api import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_URL = "/roommind/roommind-card.js"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the RoomMind integration (YAML, runs once)."""
    hass.data.setdefault(DOMAIN, {})
    async_register_websocket_commands(hass)
    async_register_device_hold_services(hass)
    async_register_heat_source_services(hass)
    async_register_laundry_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up RoomMind from a config entry."""
    # Ensure the store is created and loaded (once across all entries)
    store = hass.data[DOMAIN].get("store")
    if not store:
        await _async_migrate_storage(hass)
        store = RoomMindStore(hass)
        await store.async_load()
        hass.data[DOMAIN]["store"] = store

    clear_valve_cache()  # after an unload, which stopped valve control (#413)
    coordinator = RoomMindCoordinator(hass, entry)
    # Before the first refresh: an area created or deleted during setup is not missed (#494);
    # events arriving before the coordinator is stored are reconciled by its cycle
    entry.async_on_unload(async_track_area_changes(hass))
    entry.async_on_unload(async_track_homekit_calls(hass, coordinator))
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    hass.data[DOMAIN]["coordinator"] = coordinator
    # A restart does not unload the entry
    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_FINAL_WRITE, coordinator.async_save_on_stop))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Clean up orphaned entities (e.g. cover entities for rooms without covers, resting rooms)
    coordinator.cleanup_orphaned_entities()

    await _async_register_panel(hass)
    await _async_register_card(hass)
    await _async_check_version_mismatch(hass)

    return True


def async_track_area_changes(hass: HomeAssistant) -> Callable[[], None]:
    """A room rests while its Home Assistant area is deleted and runs again once it is back (#494)."""

    async def _async_area_updated(event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        area_id = event.data["area_id"]
        data = hass.data.get(DOMAIN, {})
        store, coordinator = data.get("store"), data.get("coordinator")
        if store is None or coordinator is None or store.get_room(area_id) is None:
            return
        if event.data["action"] == "remove":
            _LOGGER.info("Area '%s' was deleted, its room rests until the area is back or it is deleted", area_id)
            await coordinator.async_room_paused(area_id)
        elif event.data["action"] == "create":
            _LOGGER.info("Area '%s' is back, its room runs again", area_id)
            await coordinator.async_room_resumed(area_id)

    unsub: Callable[[], None] = hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, _async_area_updated)
    return unsub


def async_track_homekit_calls(hass: HomeAssistant, coordinator: RoomMindCoordinator) -> Callable[[], None]:
    """Remember the calls HomeKit makes, which have no user.

    HomeKit fires this event just before each service call, with the same context.
    """

    @callback
    def _homekit_call(event: Event) -> None:
        coordinator.homekit_calls.append(event.context.id)

    unsub: Callable[[], None] = hass.bus.async_listen("homekit_state_change", _homekit_call)
    return unsub


async def _async_migrate_storage(hass: HomeAssistant) -> None:
    """Migrate storage from old 'roomsense' name if present."""
    storage_dir = Path(hass.config.path(".storage"))
    await hass.async_add_executor_job(_migrate_storage_sync, storage_dir)


def _migrate_storage_sync(storage_dir: Path) -> None:
    """Blocking portion of storage migration — must run in an executor."""
    # Rename main storage file
    old_path = storage_dir / "roomsense"
    new_path = storage_dir / "roommind"
    if old_path.exists() and not new_path.exists():
        old_path.rename(new_path)
        _LOGGER.info("Migrated storage file from 'roomsense' to 'roommind'")
    # Update the internal storage key so HA's Store recognises the data
    if new_path.exists():
        try:
            data = json.loads(new_path.read_text())
            if data.get("key") == "roomsense":
                data["key"] = "roommind"
                new_path.write_text(json.dumps(data, indent=2))
                _LOGGER.info("Migrated storage key from 'roomsense' to 'roommind'")
        except Exception:
            _LOGGER.warning("Failed to migrate storage key")
    # Migrate history CSV directory
    import shutil

    old_history = storage_dir / "roomsense_history"
    new_history = storage_dir / "roommind_history"
    if old_history.exists():
        if not new_history.exists():
            old_history.rename(new_history)
            _LOGGER.info("Migrated history directory to 'roommind_history'")
        else:
            # Both exist — merge old CSVs into new (append old data before new)
            for old_csv in old_history.iterdir():
                new_csv = new_history / old_csv.name
                if new_csv.exists():
                    old_lines = old_csv.read_text().splitlines()
                    new_lines = new_csv.read_text().splitlines()
                    # old_lines[0] is header, old_lines[1:] is data
                    # new_lines[0] is header, new_lines[1:] is new data
                    merged = old_lines + new_lines[1:]
                    new_csv.write_text("\n".join(merged) + "\n")
                else:
                    old_csv.rename(new_csv)
            shutil.rmtree(old_history)
            _LOGGER.info("Merged old history into 'roommind_history'")


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a RoomMind config entry."""
    unload_ok: bool = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await _async_release_all_valves(hass)
        coordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_save_on_stop()
        hass.data[DOMAIN].pop("coordinator", None)
        clear_sent()

    # Remove panel if no loaded entries remain (store/flags stay in hass.data)
    if not any(e.entry_id in hass.data[DOMAIN] for e in hass.config_entries.async_entries(DOMAIN)):
        async_remove_panel(hass, "roommind")
        hass.data[DOMAIN].pop("panel_registered", None)

    return unload_ok


async def _async_check_version_mismatch(hass: HomeAssistant) -> None:
    """Compare in-memory VERSION (from boot) with manifest.json on disk."""
    manifest_path = Path(__file__).parent / "manifest.json"
    try:
        disk_version: str = await hass.async_add_executor_job(lambda: json.loads(manifest_path.read_text())["version"])
    except Exception:
        return

    if disk_version != VERSION:
        ir.async_create_issue(
            hass,
            DOMAIN,
            "restart_required",
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="restart_required",
            translation_placeholders={"version": disk_version},
        )
        _LOGGER.warning(
            "RoomMind on disk is %s but running %s – restart required",
            disk_version,
            VERSION,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, "restart_required")


async def _async_register_card(hass: HomeAssistant) -> None:
    """Load the dashboard card on every frontend page, so it needs no manual resource (#346).

    The content digest in the query makes browsers fetch the new card after an update,
    as for the panel.
    """
    if hass.data[DOMAIN].get("card_registered"):
        return

    card_js = Path(__file__).parent / "frontend" / "roommind-card.js"
    if not card_js.exists():
        _LOGGER.warning("RoomMind card JS not found at %s – dashboard card not available", card_js)
        return

    card_digest = await hass.async_add_executor_job(lambda: hashlib.sha256(card_js.read_bytes()).hexdigest()[:12])

    try:
        await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(card_js), False)])
    except RuntimeError:
        _LOGGER.debug("RoomMind card static path already registered")

    add_extra_js_url(hass, f"{CARD_URL}?v={card_digest}")
    hass.data[DOMAIN]["card_registered"] = True


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Register the RoomMind custom panel in the sidebar."""
    if hass.data[DOMAIN].get("panel_registered"):
        return

    panel_js = Path(__file__).parent / "frontend" / "roommind-panel.js"
    if not panel_js.exists():
        _LOGGER.warning(
            "RoomMind panel JS not found at %s – sidebar panel not registered",
            panel_js,
        )
        return

    # HA's custom panel loader and browsers may retain the old JS under a
    # fixed URL after an update, even if the file on disk is newer. Use a
    # content-derived version so each deployment gets a fresh cache key.
    panel_digest = await hass.async_add_executor_job(lambda: hashlib.sha256(panel_js.read_bytes()).hexdigest()[:12])

    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig("/roommind/roommind-panel.js", str(panel_js), False)]
        )
    except RuntimeError:
        _LOGGER.debug("RoomMind static path already registered")

    try:
        async_register_built_in_panel(
            hass,
            component_name="custom",
            sidebar_title="RoomMind",
            sidebar_icon="mdi:home-thermometer",
            frontend_url_path="roommind",
            config={
                "_panel_custom": {
                    "name": "roommind-panel",
                    "embed_iframe": False,
                    "trust_external": False,
                    "js_url": f"/roommind/roommind-panel.js?v={panel_digest}",
                }
            },
        )
    except ValueError:
        _LOGGER.debug("RoomMind panel already registered")

    hass.data[DOMAIN]["panel_registered"] = True
    _LOGGER.info("RoomMind panel registered in sidebar")


async def _async_release_all_valves(hass: HomeAssistant) -> None:
    """Hand pinned valves back to their TRVs (#413): without RoomMind nobody would.

    A reload pins them again on the next cycle.
    """
    store = hass.data.get(DOMAIN, {}).get("store")
    if store is None:
        await async_release_all_valves(hass, {})
        return
    rooms = store.get_rooms()
    running = rooms_with_area(hass, rooms)
    running_eids = {e for r in running.values() for e in get_all_entity_ids(r.get("devices", []))}
    # A resting room's valve goes back without its old target (#494)
    resting_eids = {
        e for a, r in rooms.items() if a not in running for e in get_all_entity_ids(r.get("devices", []))
    } - running_eids
    await async_release_all_valves(hass, configured_valves(rooms), no_hand_back=resting_eids)
