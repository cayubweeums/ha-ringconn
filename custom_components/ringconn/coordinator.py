"""Poll a RingConn through whichever HA Bluetooth scanner hears it best."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_SCAN_INTERVAL_MIN, DOMAIN, MIN_CONNECT_RSSI, VALIDATED_GENERATION
from .debug import FrameCapture, debug_enabled
from .protocol import generation_from_firmware
from .session import RingConnSession
from .snapshot import failure_snapshot, last_sync_now

_LOGGER = logging.getLogger(__name__)
_STORE_VERSION = 1


def _connectable_ble_device(hass: HomeAssistant, address: str):
    """Return the BLE device from the strongest connectable scanner that heard it."""
    rows = bluetooth.async_scanner_devices_by_address(
        hass, address, connectable=True
    )
    if not rows:
        return None, None, None

    def _rssi(row: Any) -> int:
        adv = getattr(row, "advertisement", None)
        value = getattr(adv, "rssi", None)
        if value is None:
            value = getattr(getattr(row, "ble_device", None), "rssi", None)
        return -999 if value is None else int(value)

    best = max(rows, key=_rssi)
    ble_device = getattr(best, "ble_device", None)
    scanner = getattr(best, "scanner", None)
    source = getattr(scanner, "source", None) or getattr(ble_device, "source", None)
    rssi = _rssi(best)
    return ble_device, source, None if ble_device is None or rssi == -999 else rssi


class RingConnCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        hass: HomeAssistant,
        *,
        address: str,
        name: str,
        debug: bool = False,
        scan_interval_min: int = DEFAULT_SCAN_INTERVAL_MIN,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=scan_interval_min),
        )
        self.address = address.upper()
        self.device_name = name
        self.debug = debug
        self._store = Store(hass, _STORE_VERSION, f"{DOMAIN}.{self.address}.pages")
        self._pages: list[str] = []
        self._store_loaded = False
        self._measure_next = False
        self.last_capture = FrameCapture(enabled=False)

    async def _async_setup(self) -> None:
        await self._load_store()

    async def _load_store(self) -> None:
        if self._store_loaded:
            return
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self._pages = list(stored.get("pages") or [])
        self._store_loaded = True

    def _persist_page(self, page: bytes) -> None:
        self._pages.append(page.hex())

    def _soft_fail(self, err: Exception) -> dict[str, Any]:
        _LOGGER.warning(
            "soft-fail sync for %s: %s",
            self.address,
            err,
        )
        return failure_snapshot(self.data, err, debug=self.debug)

    async def _async_update_data(self) -> dict[str, Any]:
        await self._load_store()
        ble_device, source, rssi = _connectable_ble_device(self.hass, self.address)
        if ble_device is None:
            err = UpdateFailed(
                f"RingConn {self.address} not seen by any connectable Bluetooth adapter/proxy"
            )
            return self._soft_fail(err)
        if rssi is not None and int(rssi) < MIN_CONNECT_RSSI:
            err = UpdateFailed(
                f"RingConn {self.address} RSSI {rssi} dBm below {MIN_CONNECT_RSSI}"
            )
            return self._soft_fail(err)
        client = None
        capture = FrameCapture(enabled=self.debug)
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self.device_name or self.address,
                max_attempts=3,
                ble_device_callback=lambda: _connectable_ble_device(
                    self.hass, self.address
                )[0],
            )
            session = RingConnSession(
                client,
                address=self.address,
                persist_page=self._persist_page,
                capture=capture,
            )
            _LOGGER.info(
                "connect %s source=%s rssi=%s",
                self.address,
                source,
                rssi,
            )
            metrics = await session.run(measure=self._measure_next)
        except Exception as err:  # noqa: BLE001 - keep setup loaded on first BLE failure
            self.last_capture = capture
            return self._soft_fail(err)
        finally:
            if client is not None:
                await client.disconnect()
            payload: dict[str, Any] = {"pages": self._pages[-500:]}
            if self.debug:
                payload["debug_frames"] = capture.frames[-500:]
            await self._store.async_save(payload)
        self.last_capture = capture
        generation = generation_from_firmware(metrics.get("firmware"))
        prior = self.data or {}
        merged = {**prior, **{k: v for k, v in metrics.items() if v is not None}}
        merged.update(
            {
                "ble_rssi": rssi,
                "ble_source": source,
                "generation": generation,
                "validated": generation == VALIDATED_GENERATION,
                "last_sync": last_sync_now(),
            }
        )
        if self.debug:
            merged.update(
                {
                    "debug_sync_ok": True,
                    "debug_last_error": None,
                    **capture.summary(),
                }
            )
            _LOGGER.info(
                "debug capture frames=%s unknown=%s",
                merged.get("debug_frame_count"),
                merged.get("debug_unknown_opcodes"),
            )
        else:
            for key in list(merged):
                if str(key).startswith("debug_"):
                    merged.pop(key, None)
        return merged

    async def async_measure_and_sync(self) -> None:
        self._measure_next = True
        try:
            await self.async_refresh()
        finally:
            self._measure_next = False


def coordinator_debug_flag(options: dict[str, Any] | None) -> bool:
    return debug_enabled(options)
