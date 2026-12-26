"""RingConn local Bluetooth integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN, history_retention_days, scan_interval_minutes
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
        retention_days=history_retention_days(entry.options),
    )
    # Finish setup before the GATT session so the config flow cannot spin on BLE.
    entry.runtime_data = coordinator
    await coordinator.async_restore()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    hass.async_create_task(coordinator.async_refresh())
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RingConnConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
