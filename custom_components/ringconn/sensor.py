"""RingConn sensors.

Sleep stages are not on the wire; the sleep_* values are estimates computed by
sleep_stages.py from heart rate, HRV and motion.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from typing import Any

from .const import DOMAIN
from .coordinator import RingConnCoordinator
from .debug import debug_sensor_keys, log_summary
from .snapshot import timestamp_native_value

SENSORS: tuple[tuple[str, str | None, SensorDeviceClass | None, str | None], ...] = (
    ("battery", PERCENTAGE, SensorDeviceClass.BATTERY, None),
    ("steps", None, None, "steps"),
    ("heart_rate", "bpm", None, "heart_rate"),
    ("hrv_rmssd", "ms", None, "hrv"),
    ("spo2", PERCENTAGE, None, "spo2"),
    ("respiratory_rate", "brpm", None, "respiratory_rate"),
    ("skin_temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, None),
    ("skin_temperature_2", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, "skin_temperature_2"),
    ("ntc1_temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, "ntc1_temperature"),
    ("ntc2_temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, "ntc2_temperature"),
    ("charging", None, None, "charging"),
    ("in_case", None, None, "in_case"),
    ("battery_mv", "mV", None, "battery_mv"),
    ("ble_rssi", SIGNAL_STRENGTH_DECIBELS_MILLIWATT, SensorDeviceClass.SIGNAL_STRENGTH, None),
    ("firmware", None, None, "firmware"),
    ("model_number", None, None, "model_number"),
    ("serial_number", None, None, "serial_number"),
    ("hardware_revision", None, None, "hardware_revision"),
    ("manufacturer", None, None, "manufacturer"),
    ("case_battery", PERCENTAGE, SensorDeviceClass.BATTERY, "case_battery"),
    ("generation", None, None, "generation"),
    ("last_sync", None, SensorDeviceClass.TIMESTAMP, None),
    ("ble_source", None, None, "ble_source"),
    ("last_sleep_duration", "min", SensorDeviceClass.DURATION, "last_sleep_duration"),
    ("sleep_deep", "min", SensorDeviceClass.DURATION, "sleep_deep"),
    ("sleep_rem", "min", SensorDeviceClass.DURATION, "sleep_rem"),
    ("sleep_light", "min", SensorDeviceClass.DURATION, "sleep_light"),
    ("sleep_awake", "min", SensorDeviceClass.DURATION, "sleep_awake"),
    ("sleep_respiratory_rate", "br/min", None, "sleep_respiratory_rate"),
    ("sleep_start", None, SensorDeviceClass.TIMESTAMP, "sleep_start"),
    ("sleep_end", None, SensorDeviceClass.TIMESTAMP, "sleep_end"),
    ("last_ring_event", None, SensorDeviceClass.TIMESTAMP, "last_ring_event"),
)

# Raw diagnostics: shown only when enabled in the entity registry.
_DIAGNOSTIC_KEYS = (
    "work_mode",
    "history_confidence",
    "history_counter",
    "history_motion",
    "ntc1_temperature",
    "ntc2_temperature",
    "last_ring_event",
)

_DEVICE_INFO_KEYS = ("model_number", "serial_number", "hardware_revision", "manufacturer")

_MEASUREMENT_KEYS = (
    "battery",
    "case_battery",
    "heart_rate",
    "hrv_rmssd",
    "spo2",
    "respiratory_rate",
    "sleep_respiratory_rate",
    "skin_temperature",
    "last_sleep_duration",
    "sleep_deep",
    "sleep_rem",
    "sleep_light",
    "sleep_awake",
)
# Compact per-night rows exposed as an attribute; the full store is larger than
# the recorder's 16 KB attribute limit.
_HISTORY_ROWS = 30
_HISTORY_KEYS = ("start_unix", "end_unix", "asleep_min", "deep_min", "rem_min", "light_min", "awake_min")

DEBUG_SENSORS: tuple[tuple[str, str | None, SensorDeviceClass | None, str | None], ...] = (
    ("debug_sync_ok", None, None, "debug_sync_ok"),
    ("debug_last_error", None, None, "debug_last_error"),
    ("debug_frame_count", None, None, "debug_frame_count"),
    ("debug_unknown_opcodes", None, None, "debug_unknown_opcodes"),
    ("debug_last_rx", None, None, "debug_last_rx"),
    ("debug_last_tx", None, None, "debug_last_tx"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RingConnCoordinator = entry.runtime_data
    rows = list(SENSORS)
    known = {row[0] for row in rows}
    rows.extend((key, None, None, key) for key in _DIAGNOSTIC_KEYS if key not in known)
    if coordinator.debug:
        rows.extend(DEBUG_SENSORS)
    entities: list = [
        RingConnSensor(
            coordinator,
            key,
            unit,
            device_class,
            translation,
            diagnostic=key in debug_sensor_keys(True) or key in _DIAGNOSTIC_KEYS,
            disabled_by_default=key in _DIAGNOSTIC_KEYS,
        )
        for key, unit, device_class, translation in rows
    ]
    if coordinator.debug:
        entities.append(RingConnDebugLogSensor(coordinator))
    async_add_entities(entities)


class RingConnSensor(CoordinatorEntity[RingConnCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RingConnCoordinator,
        key: str,
        unit: str | None,
        device_class: SensorDeviceClass | None,
        translation: str | None,
        diagnostic: bool = False,
        disabled_by_default: bool = False,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_translation_key = translation or key
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        if diagnostic or key in _DEVICE_INFO_KEYS:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        if disabled_by_default:
            self._attr_entity_registry_enabled_default = False
        # A state class is what makes HA keep long-term statistics, which
        # outlive the recorder's purge window.
        if key == "steps":
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        elif key in _MEASUREMENT_KEYS:
            self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="RingConn",
            model=coordinator.device_name,
        )

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        value = data.get(self._key)
        if self._attr_device_class == SensorDeviceClass.TIMESTAMP:
            return timestamp_native_value(value)
        return value

    @property
    def extra_state_attributes(self):
        if self._key == "last_ring_event":
            return {
                "events": [
                    {
                        "time": dt_util.utc_from_timestamp(row["unix"]).isoformat(),
                        "type": f"0x{row['type']:02X}",
                        "value": f"0x{row['value']:02X}",
                    }
                    for row in sorted(
                        self.coordinator.ring_events, key=lambda e: -e["unix"]
                    )[:_HISTORY_ROWS]
                ]
            }
        if self._key != "last_sleep_duration":
            return None
        night = (self.coordinator.data or {}).get("last_sleep_session")
        if night is None:
            return None
        return {
            **night,
            "history": [
                {key: row.get(key) for key in _HISTORY_KEYS}
                for row in self.coordinator.sleep_history[-_HISTORY_ROWS:]
            ],
        }


class RingConnDebugLogSensor(CoordinatorEntity[RingConnCoordinator], SensorEntity):
    """Rolling debug-log window: entry count with per-kind summary attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "debug_log"

    def __init__(self, coordinator: RingConnCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_debug_log"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="RingConn",
            model=coordinator.device_name,
        )

    @property
    def native_value(self) -> int:
        return len(self.coordinator.debug_log.entries)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return log_summary(self.coordinator.debug_log.entries)
