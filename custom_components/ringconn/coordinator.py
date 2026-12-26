"""Poll a RingConn through whichever HA Bluetooth scanner hears it best."""

from __future__ import annotations

import contextlib
import logging
import time
from collections import deque
from datetime import time as time_t, timedelta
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
    DEFAULT_SLEEP_END,
    DEFAULT_SLEEP_START,
    DOMAIN,
    MIN_CONNECT_RSSI,
    VALIDATED_GENERATION,
    parse_time_of_day,
)
from .debug import FrameCapture, DebugLog, debug_enabled, json_safe
from .protocol import (
    RECORD_47,
    RECORD_4C,
    RECORD_50,
    decode_47_page,
    decode_4c_page,
    decode_50_page,
    generation_from_firmware,
)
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
        sleep_start: str | time_t = DEFAULT_SLEEP_START,
        sleep_end: str | time_t = DEFAULT_SLEEP_END,
        sleep_scan_interval_min: int = 30,
        step_sync: bool = True,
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
        # The rolling debug log lives in its OWN store file so trimming and
        # size caps never touch the main persisted state.
        self._debug_store: Store | None = (
            Store(hass, 1, f"{DOMAIN}.{self.address}.debug_log") if debug else None
        )
        self.debug_log = DebugLog(enabled=debug)
        self._pages: list[str] = []
        self._store_loaded = False
        self._measure_next = False
        self._command_next: str | None = None
        self._epochs: deque[dict] = deque(maxlen=sleep_session.BUFFER_MAX)
        # Newest 0x50 event-log entries, in memory only; de-duplicated on insert.
        self._ring_events: deque[dict] = deque(maxlen=40)
        self.sleep_history: list[dict] = []
        self._retention_days = retention_days
        self._interval_s = scan_interval_min * 60
        self._sleep_start = parse_time_of_day(sleep_start) or time_t(22, 0)
        self._sleep_end = parse_time_of_day(sleep_end) or time_t(7, 0)
        self._sleep_interval_s = sleep_scan_interval_min * 60
        self._step_sync = step_sync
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
        if self.debug and self._debug_store is not None:
            stored_debug = await self._debug_store.async_load()
            if isinstance(stored_debug, dict):
                await self.debug_log.restore(list(stored_debug.get("entries") or []))
        self._store_loaded = True

    async def _record_debug_entry(
        self,
        kind: str,
        error: str | None,
        metrics: dict[str, Any] | None,
        frames: list[dict[str, Any]] | None = None,
    ) -> None:
        """One debug-log entry per sync or probe. Debug off: nothing happens."""
        if not self.debug:
            return
        # The night summary repeats every sync; its times are already separate keys.
        logged = {k: v for k, v in (metrics or {}).items() if k != "last_sleep_session"}
        entry = {
            "time": dt_util.utcnow().isoformat(),
            "kind": kind,
            "error": error,
            "metrics": json_safe(logged),
            "frames": list(frames or []),
        }
        try:
            await self.debug_log.append(entry, persist=self._persist_debug_entries)
        except Exception:  # noqa: BLE001 - debug logging must never fail a sync
            _LOGGER.warning("debug log write failed", exc_info=True)

    async def _persist_debug_entries(self, entries: list[dict[str, Any]]) -> None:
        if self._debug_store is not None:
            await self._debug_store.async_save({"entries": entries})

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
        self, data: dict[str, Any] | None
    ) -> None:
        payload: dict[str, Any] = {
            "pages": self._pages[-500:],
            "sleep_history": self.sleep_history,
            "steps_state": self._steps_state,
            "last_data": restorable(data),
        }
        await self._store.async_save(payload)

    def _persist_page(self, page: bytes) -> None:
        self._pages.append(page.hex())
        self._buffer_page(page)

    @property
    def ring_events(self) -> list[dict]:
        """Newest-first view of the in-memory 0x50 event log for sensors."""
        return sorted(self._ring_events, key=lambda e: -e["unix"])

    def _buffer_page(self, page: bytes) -> None:
        """Feed the sleep estimator, event log and step history. The ring forgets a page once ACKed."""
        if not page:
            return
        try:
            if page[0] == RECORD_4C:
                self._epochs.extend(decode_4c_page(page))
            elif page[0] == RECORD_50:
                decoded = decode_50_page(page)
                seen = {(e["unix"], e["type"], e["value"]) for e in self._ring_events}
                for entry in decoded["entries"]:  # type: ignore[typeddict-item]
                    key = (entry["unix"], entry["type"], entry["value"])
                    if key not in seen:
                        seen.add(key)
                        self._ring_events.append(entry)
            elif page[0] == RECORD_47:
                records = decode_47_page(page)
                self._steps_state = fold_steps(
                    self._steps_state,
                    None,
                    dt_util.now(),
                    [(r["unix"], r["steps"]) for r in records],
                )
        except ValueError:
            pass

    async def _flush_pages(self) -> None:
        await self._save_store(self.data)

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
                seconds=next_poll_seconds(
                    dt_util.now(),
                    self._interval_s,
                    self._sleep_interval_s,
                    self._sleep_start,
                    self._sleep_end,
                    self._step_sync,
                )
            )

    async def _sync(self) -> dict[str, Any]:
        await self._load_store()
        ble_device, source, rssi = _connectable_ble_device(self.hass, self.address)
        if ble_device is None:
            err = UpdateFailed(
                f"RingConn {self.address} not seen by any connectable Bluetooth adapter/proxy"
            )
            await self._record_debug_entry(self._debug_kind(), str(err), None)
            return self._soft_fail(err)
        if rssi is not None and int(rssi) < MIN_CONNECT_RSSI:
            err = UpdateFailed(
                f"RingConn {self.address} RSSI {rssi} dBm below {MIN_CONNECT_RSSI}"
            )
            await self._record_debug_entry(self._debug_kind(), str(err), None)
            return self._soft_fail(err)
        client = None
        capture = FrameCapture(enabled=self.debug)
        sync_error: str | None = None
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
            sync_error = str(err)
            self.last_capture = capture
            await self._record_debug_entry(self._debug_kind(), sync_error, None, capture.timed_frames())
            return self._soft_fail(err)
        finally:
            if client is not None:
                # A failed disconnect must not throw away a finished sync.
                with contextlib.suppress(Exception):
                    await client.disconnect()
            await self._save_store(self.data)
        self.last_capture = capture
        generation = generation_from_firmware(metrics.get("firmware"))
        prior = self.data or {}
        merged = {**prior, **{k: v for k, v in metrics.items() if v is not None}}
        if self._ring_events:
            newest = max(self._ring_events, key=lambda e: e["unix"])
            merged["last_ring_event"] = dt_util.utc_from_timestamp(
                newest["unix"]
            ).isoformat()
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
        now = dt_util.now()
        if metrics.get("steps") is not None:
            self._steps_state = fold_steps(self._steps_state, metrics["steps"], now)
            merged["steps"] = self._steps_state["total"]
        elif (
            self._steps_state
            and self._steps_state.get("day") == now.strftime("%Y-%m-%d")
        ):
            merged["steps"] = self._steps_state["total"]
        self._update_sleep(merged)
        await self._save_store(merged)
        await self._record_debug_entry(self._debug_kind(), None, merged, capture.timed_frames())
        return merged

    def _debug_kind(self) -> str:
        """Probe kinds map straight onto debug-log entry kinds."""
        command = self._command_next or ""
        if command.startswith("probe_"):
            return command
        return "sync"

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
        # Motion counts run 5 above resting stillness (see decode_epoch);
        # the diagnostic sensor reports movement over that floor. Independent
        # of a posted night: the newest epoch always speaks.
        if self._epochs:
            motion = self._epochs[-1].get("motion")
            data["history_motion"] = None if motion is None else max(0, motion - 5)
        if not self.sleep_history:
            return
        night = self.sleep_history[-1]
        data["last_sleep_session"] = night
        data["last_sleep_duration"] = night.get("asleep_min", night["duration_min"])
        for stage in ("deep", "rem", "light", "awake"):
            data[f"sleep_{stage}"] = night.get(f"{stage}_min")
        data["sleep_respiratory_rate"] = night.get("respiratory_rate")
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
