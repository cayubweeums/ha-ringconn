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


async def async_setup_entry(
    hass: HomeAssistant,
    entry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([RingConnMeasureButton(entry.runtime_data, MEASURE_AND_SYNC)])


class RingConnMeasureButton(CoordinatorEntity[RingConnCoordinator], ButtonEntity):
    """Trigger documented live HR and SpO2, then the usual sync."""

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

    async def async_press(self) -> None:
        await self.coordinator.async_measure_and_sync()
