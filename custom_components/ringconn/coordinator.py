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
from homeassistant.util import dt as dt_util

from .const import DEFAULT_SCAN_INTERVAL_MIN, DOMAIN, MIN_CONNECT_RSSI, VALIDATED_GENERATION
from .debug import FrameCapture, debug_enabled
from .protocol import generation_from_firmware
from .session import RingConnSession

_LOGGER = logging.getLogger(__name__)
_STORE_VERSION = 1


class RingConnCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        hass: HomeAssistant,
        *,
        address: str,
        name: str,
        debug: bool = False,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=DEFAULT_SCAN_INTERVAL_MIN),
        )
        self.address = address.upper()
        self.device_name = name
        self.debug = debug
        self._store = Store(hass, _STORE_VERSION, f"{DOMAIN}.{self.address}.pages")
        self._pages: list[str] = []
        self._store_loaded = False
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
        prior = dict(self.data or {})
        if self.debug:
            prior.update(
                {
                    "debug_sync_ok": False,
                    "debug_last_error": str(err),
                }
            )
        return prior

    async def _async_update_data(self) -> dict[str, Any]:
        await self._load_store()
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            err = UpdateFailed(
                f"RingConn {self.address} not seen by any connectable Bluetooth adapter/proxy"
            )
            if self.data:
                return self._soft_fail(err)
            raise err
        rssi = getattr(ble_device, "rssi", None)
        source = getattr(ble_device, "source", None)
        if rssi is not None and int(rssi) < MIN_CONNECT_RSSI:
            err = UpdateFailed(
                f"RingConn {self.address} RSSI {rssi} dBm below {MIN_CONNECT_RSSI}"
            )
            if self.data:
                return self._soft_fail(err)
            raise err
        client = None
        capture = FrameCapture(enabled=self.debug)
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self.device_name or self.address,
                max_attempts=3,
                ble_device_callback=lambda: bluetooth.async_ble_device_from_address(
                    self.hass, self.address, connectable=True
                ),
            )
            session = RingConnSession(
                client,
                address=self.address,
                persist_page=self._persist_page,
                capture=capture,
            )
            metrics = await session.run()
        except Exception as err:  # noqa: BLE001 - keep last-good metrics on BLE failure
            self.last_capture = capture
            if self.data:
                return self._soft_fail(err)
            raise UpdateFailed(str(err)) from err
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
                "last_sync": dt_util.utcnow().isoformat(),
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


def coordinator_debug_flag(options: dict[str, Any] | None) -> bool:
    return debug_enabled(options)
