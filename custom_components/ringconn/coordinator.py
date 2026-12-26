"""Poll a RingConn through whichever HA Bluetooth scanner hears it best."""

from __future__ import annotations

import contextlib
import logging
import time
from collections import deque
from datetime import timedelta
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import sleep_history, sleep_session
from .const import (
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    MIN_CONNECT_RSSI,
    VALIDATED_GENERATION,
)
from .debug import FrameCapture, debug_enabled
from .protocol import RECORD_4C, decode_4c_page, generation_from_firmware
from .session import RingConnSession
from .snapshot import failure_snapshot, last_sync_now, restorable
from .steps import fold_steps, next_poll_seconds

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
        retention_days: int | None = DEFAULT_HISTORY_RETENTION_DAYS,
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
        self._command_next: str | None = None
        self._epochs: deque[dict] = deque(maxlen=sleep_session.BUFFER_MAX)
        self.sleep_history: list[dict] = []
        self._retention_days = retention_days
        self._interval_s = scan_interval_min * 60
        self._steps_state: dict | None = None
        self.last_capture = FrameCapture(enabled=False)

    async def async_restore(self) -> None:
        """Load persisted state before entities exist so they never start unknown."""
        await self._load_store()

    async def _load_store(self) -> None:
        if self._store_loaded:
            return
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self._pages = list(stored.get("pages") or [])
            self._replay_persisted_pages()
            self.sleep_history = list(stored.get("sleep_history") or [])
            self._steps_state = stored.get("steps_state")
            self.data = restorable(stored.get("last_data"))
        self._store_loaded = True

    def _replay_persisted_pages(self) -> None:
        """Rebuild the vitals buffer from persisted pages so sleep state survives restarts."""
        for page_hex in self._pages:
            try:
                page = bytes.fromhex(page_hex)
            except ValueError:
                continue
            if page[:1] != bytes([RECORD_4C]):
                continue
            try:
                epochs = decode_4c_page(page)
            except ValueError:
                continue
            self._epochs.extend(epochs)

    async def _save_store(
        self, data: dict[str, Any] | None, capture: FrameCapture
    ) -> None:
        payload: dict[str, Any] = {
            "pages": self._pages[-500:],
            "sleep_history": self.sleep_history,
            "steps_state": self._steps_state,
            "last_data": restorable(data),
        }
        if self.debug:
            payload["debug_frames"] = capture.frames[-500:]
        await self._store.async_save(payload)

    def _persist_page(self, page: bytes) -> None:
        self._pages.append(page.hex())
        self._buffer_page(page)

    def _buffer_page(self, page: bytes) -> None:
        """Feed the sleep estimator. The ring forgets a page once it is ACKed."""
        if page and page[0] == RECORD_4C:
            self._epochs.extend(decode_4c_page(page))

    async def _flush_pages(self) -> None:
        await self._save_store(self.data, self.last_capture)

    def _soft_fail(self, err: Exception) -> dict[str, Any]:
        _LOGGER.warning(
            "soft-fail sync for %s: %s",
            self.address,
            err,
        )
        return failure_snapshot(self.data, err, debug=self.debug)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self._sync()
        finally:
            # The coordinator schedules the next run from this after we return.
            self.update_interval = timedelta(
                seconds=next_poll_seconds(time.time(), self._interval_s)
            )

    async def _sync(self) -> dict[str, Any]:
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
                flush_pages=self._flush_pages,
                capture=capture,
            )
            _LOGGER.info(
                "connect %s source=%s rssi=%s",
                self.address,
                source,
                rssi,
            )
            metrics = await session.run(
                measure=self._measure_next, command=self._command_next
            )
        except Exception as err:  # noqa: BLE001 - keep setup loaded on first BLE failure
            self.last_capture = capture
            return self._soft_fail(err)
        finally:
            if client is not None:
                # A failed disconnect must not throw away a finished sync.
                with contextlib.suppress(Exception):
                    await client.disconnect()
            await self._save_store(self.data, capture)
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
        if metrics.get("steps") is not None:
            self._steps_state = fold_steps(
                self._steps_state, metrics["steps"], dt_util.now()
            )
            merged["steps"] = self._steps_state["total"]
        self._update_sleep(merged)
        await self._save_store(merged, capture)
        return merged

    def _update_sleep(self, data: dict[str, Any]) -> None:
        now = int(time.time())
        state = sleep_session.observe(
            list(self._epochs),
            now,
            stale_s=max(sleep_session.SLEEP_STALE_S, 2 * self._interval_s),
        )
        data["sleep_in_progress"] = state["sleep_in_progress"]
        self.sleep_history = sleep_history.merge(
            self.sleep_history, state["sessions"], now, self._retention_days
        )
        if not self.sleep_history:
            return
        night = self.sleep_history[-1]
        data["last_sleep_session"] = night
        data["last_sleep_duration"] = night.get("asleep_min", night["duration_min"])
        for stage in ("deep", "rem", "light", "awake"):
            data[f"sleep_{stage}"] = night.get(f"{stage}_min")
        for key in ("start", "end"):
            data[f"sleep_{key}"] = dt_util.utc_from_timestamp(
                night[f"{key}_unix"]
            ).isoformat()

    async def async_measure_and_sync(self) -> None:
        self._measure_next = True
        try:
            await self.async_refresh()
        finally:
            self._measure_next = False

    async def async_send(self, command: str) -> None:
        self._command_next = command
        try:
            await self.async_refresh()
        finally:
            self._command_next = None


def coordinator_debug_flag(options: dict[str, Any] | None) -> bool:
    return debug_enabled(options)
