"""Diagnostics dump. Empty of frames unless debug mode is on."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .coordinator import RingConnCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: RingConnCoordinator = entry.runtime_data
    if not coordinator.debug:
        return {"debug": False}
    capture = coordinator.last_capture
    return {
        "debug": True,
        "address": coordinator.address,
        "frames": capture.frames,
        "unknown_opcodes": capture.unknown_opcodes,
        "debug_log": coordinator.debug_log.entries,
        "data": coordinator.data or {},
        "sleep_history": coordinator.sleep_history,
    }
