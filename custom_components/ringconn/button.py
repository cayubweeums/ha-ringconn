"""On-demand live measure, then history/telemetry sync."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RingConnCoordinator

MEASURE_AND_SYNC = ButtonEntityDescription(
    key="measure_and_sync",
    translation_key="measure_and_sync",
)

VIBRATE = ButtonEntityDescription(
    key="vibrate",
    translation_key="vibrate",
)

VIBRATE_LONG = ButtonEntityDescription(
    key="vibrate_long",
    translation_key="vibrate_long",
)

FIND_RING = ButtonEntityDescription(
    key="find_ring",
    translation_key="find_ring",
)

PROBE_PPG = ButtonEntityDescription(key="probe_ppg", translation_key="probe_ppg")
PROBE_ACCEL = ButtonEntityDescription(key="probe_accel", translation_key="probe_accel")
PROBE_WORKOUT = ButtonEntityDescription(key="probe_workout", translation_key="probe_workout")


async def async_setup_entry(
    hass: HomeAssistant,
    entry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities = [
        RingConnMeasureButton(coordinator, MEASURE_AND_SYNC),
        RingConnCommandButton(coordinator, VIBRATE, "vibrate", enabled_by_default=False),
        RingConnCommandButton(coordinator, VIBRATE_LONG, "vibrate_long", enabled_by_default=False),
        RingConnCommandButton(coordinator, FIND_RING, "find"),
    ]
    if coordinator.debug:
        entities.extend(
            [
                RingConnCommandButton(coordinator, PROBE_PPG, "probe_ppg"),
                RingConnCommandButton(coordinator, PROBE_ACCEL, "probe_accel"),
                RingConnCommandButton(coordinator, PROBE_WORKOUT, "probe_workout"),
            ]
        )
    async_add_entities(entities)


class _RingConnButton(CoordinatorEntity[RingConnCoordinator]):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RingConnCoordinator,
        description: ButtonEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}_{description.key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="RingConn",
            model=coordinator.device_name,
        )


class RingConnMeasureButton(_RingConnButton, ButtonEntity):
    """Trigger documented live HR and SpO2, then the usual sync."""

    async def async_press(self) -> None:
        await self.coordinator.async_measure_and_sync()


class RingConnCommandButton(_RingConnButton, ButtonEntity):
    """Send a one-off ring command (vibrate, find), then sync as usual."""

    def __init__(
        self,
        coordinator: RingConnCoordinator,
        description: ButtonEntityDescription,
        command: str,
        *,
        enabled_by_default: bool = True,
    ) -> None:
        super().__init__(coordinator, description)
        self._command = command
        self._attr_entity_registry_enabled_default = enabled_by_default

    async def async_press(self) -> None:
        await self.coordinator.async_send(self._command)
