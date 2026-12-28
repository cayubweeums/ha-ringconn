"""RingConn local Bluetooth integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_KEEP_CONNECTED,
    CONF_LEAVE_HISTORY,
    CONF_SLEEP_END,
    CONF_SLEEP_SCAN_INTERVAL,
    CONF_SLEEP_START,
    CONF_STEP_SYNC,
    DEFAULT_KEEP_CONNECTED,
    DEFAULT_LEAVE_HISTORY,
    DEFAULT_SLEEP_END,
    DEFAULT_SLEEP_START,
    DOMAIN,
    history_retention_days,
    scan_interval_minutes,
    sleep_scan_interval_minutes,
)
from .coordinator import RingConnCoordinator, coordinator_debug_flag

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]

type RingConnConfigEntry = ConfigEntry[RingConnCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: RingConnConfigEntry) -> bool:
    coordinator = RingConnCoordinator(
        hass,
        address=entry.data["address"],
        name=entry.data.get("name") or entry.title,
        debug=coordinator_debug_flag(entry.options),
        scan_interval_min=scan_interval_minutes(entry.options),
        sleep_start=entry.options.get(CONF_SLEEP_START, DEFAULT_SLEEP_START),
        sleep_end=entry.options.get(CONF_SLEEP_END, DEFAULT_SLEEP_END),
        sleep_scan_interval_min=sleep_scan_interval_minutes(entry.options),
        step_sync=bool(entry.options.get(CONF_STEP_SYNC, True)),
        keep_connected=bool(
            entry.options.get(CONF_KEEP_CONNECTED, DEFAULT_KEEP_CONNECTED)
        ),
        retention_days=history_retention_days(entry.options),
        leave_history=bool(
            entry.options.get(CONF_LEAVE_HISTORY, DEFAULT_LEAVE_HISTORY)
        ),
    )
    # Finish setup before the GATT session so the config flow cannot spin on BLE.
    entry.runtime_data = coordinator
    await coordinator.async_restore()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    entry.async_on_unload(coordinator.async_start_keepalive())
    entry.async_on_unload(coordinator.async_start_watch())

    async def _close(_event) -> None:
        await coordinator.async_close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _close)
    )
    hass.async_create_task(coordinator.async_refresh())
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RingConnConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_close()
    return unloaded
