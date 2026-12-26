"""RingConn binary sensors."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import RingConnCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RingConnCoordinator = entry.runtime_data
    async_add_entities(
        [
            RingConnBinarySensor(coordinator, "sleep_in_progress"),
            RingConnBinarySensor(
                coordinator, "case_charging", BinarySensorDeviceClass.BATTERY_CHARGING
            ),
            RingConnConnectedSensor(
                coordinator, "connected", BinarySensorDeviceClass.CONNECTIVITY
            ),
        ]
    )


class RingConnBinarySensor(CoordinatorEntity[RingConnCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RingConnCoordinator,
        key: str,
        device_class: BinarySensorDeviceClass | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_translation_key = key
        self._attr_device_class = device_class
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="RingConn",
            model=coordinator.device_name,
        )

    @property
    def is_on(self) -> bool | None:
        value = (self.coordinator.data or {}).get(self._key)
        return None if value is None else bool(value)


class RingConnConnectedSensor(RingConnBinarySensor):
    """Whether the link is up right now, so commands will act at once."""

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.link.connected
