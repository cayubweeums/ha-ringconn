"""Sync a RingConn and hold its Bluetooth link."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import time as time_t, timedelta
from typing import Any

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import sleep_history, sleep_session
from .const import (
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_KEEP_CONNECTED,
    DEFAULT_SCAN_INTERVAL_MIN,
    DEFAULT_SLEEP_END,
    DEFAULT_SLEEP_START,
    DOMAIN,
    KEEPALIVE_INTERVAL,
    RECONNECT_DELAY_S,
    RETRY_S,
    VALIDATED_GENERATION,
    parse_time_of_day,
)
from .debug import FrameCapture, DebugLog, debug_enabled, json_safe
from .eventlog import EventLog
from .link import RingLink
from .presence import RingWatch
from .protocol import (
    RECORD_47,
    RECORD_4C,
    RECORD_50,
    decode_47_page,
    decode_4c_page,
    decode_50_page,
    generation_from_firmware,
)
from .snapshot import failure_snapshot, last_sync_now, restorable
from .steps import fold_steps, next_poll_seconds

_LOGGER = logging.getLogger(__name__)
_STORE_VERSION = 1
_LOG_FLUSH = timedelta(seconds=10)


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
        keep_connected: bool = DEFAULT_KEEP_CONNECTED,
        retention_days: int | None = DEFAULT_HISTORY_RETENTION_DAYS,
        leave_history: bool = False,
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
        # Days of link and ring events, for improving the integration later.
        self.events = EventLog(
            hass.config.path("ringconn_logs"),
            self.address.replace(":", "").lower(),
            enabled=debug,
        )
        self._watch: RingWatch | None = None
        self._trigger = "startup"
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
        self.keep_connected = keep_connected
        self._failures = 0
        self._last_error: str | None = None
        self._cancel_reconnect: Callable[[], None] | None = None
        self.link = RingLink(
            hass,
            address=self.address,
            name=name or self.address,
            persist_page=self._persist_page,
            flush_pages=self._flush_pages,
            on_change=self.async_update_listeners,
            on_drop=self._link_dropped,
            log=self.events,
            leave_history=leave_history,
        )

    def async_start_keepalive(self) -> Callable[[], None]:
        return async_track_time_interval(self.hass, self._keepalive, KEEPALIVE_INTERVAL)

    def async_start_watch(self) -> Callable[[], None]:
        """Listen for the ring's broadcasts and keep the event log written."""
        self._watch = RingWatch(
            self.hass,
            address=self.address,
            log=self.events,
            state=lambda: (
                self.keep_connected and not self.hass.is_stopping,
                self.link.connected or self.link.lock.locked(),
                self._failures,
            ),
            reconnect=self._reconnect_now,
        )
        cancel = [self._watch.start()]
        if self.events.enabled:
            cancel.append(
                async_track_time_interval(self.hass, self._flush_events, _LOG_FLUSH)
            )
        self.events.emit(
            "start",
            ha_version=HA_VERSION,
            every_packet=self._watch.every_packet,
            keep_connected=self.keep_connected,
            scan_interval_s=self._interval_s,
            sleep_interval_s=self._sleep_interval_s,
            sleep_window=[str(self._sleep_start), str(self._sleep_end)],
            step_sync=self._step_sync,
        )

        def _stop() -> None:
            for unsubscribe in cancel:
                unsubscribe()

        return _stop

    async def _flush_events(self, _now: Any = None) -> None:
        if pending := self.events.take():
            await self.hass.async_add_executor_job(self.events.write, pending)

    @callback
    def _reconnect_now(self) -> None:
        if self._cancel_reconnect is not None:
            self._cancel_reconnect()
            self._cancel_reconnect = None
        self._trigger = "advertisement"
        self.hass.async_create_task(self.async_request_refresh())

    def _link_dropped(self) -> None:
        if self._watch is not None:
            self._watch.link_dropped()
        self._schedule_reconnect()

    async def _keepalive(self, _now: Any = None) -> None:
        if not self.link.connected or self.link.lock.locked():
            return
        async with self.link.lock:
            session = self.link.session
            if session is None:
                return
            started = time.monotonic()
            try:
                telemetry = await session.keepalive()
            except Exception as err:  # noqa: BLE001 - a dead link, reconnect it
                _LOGGER.debug("keepalive failed: %s", err)
                self.events.emit("keepalive", ok=False, error=str(err))
                await self.link.drop("keepalive_failed")
                self._schedule_reconnect()
            else:
                self.events.emit(
                    "keepalive",
                    ok=True,
                    seconds=round(time.monotonic() - started, 2),
                    telemetry=telemetry,
                )

    def _schedule_reconnect(self) -> None:
        if not self.keep_connected or self.hass.is_stopping:
            return

        @callback
        def _reconnect(_now: Any) -> None:
            self._cancel_reconnect = None
            self._trigger = "reconnect"
            self.hass.async_create_task(self.async_request_refresh())

        if self._cancel_reconnect is None:
            self._cancel_reconnect = async_call_later(
                self.hass, RECONNECT_DELAY_S, _reconnect
            )

    async def async_close(self) -> None:
        """Release the ring and its adapter slot."""
        if self._cancel_reconnect is not None:
            self._cancel_reconnect()
            self._cancel_reconnect = None
        # No more refreshes, including one the advertisement watch just queued.
        await self.async_shutdown()
        await self.link.drop("unload")
        await self._flush_events()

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
            seconds = next_poll_seconds(
                dt_util.now(),
                self._interval_s,
                self._sleep_interval_s,
                self._sleep_start,
                self._sleep_end,
                self._step_sync,
            )
            if self._failures:
                # Try again soon instead of waiting out the whole interval.
                retry = RETRY_S[min(self._failures, len(RETRY_S)) - 1]
                seconds = min(seconds, retry)
            self.update_interval = timedelta(seconds=seconds)

    async def _sync(self) -> dict[str, Any]:
        await self._load_store()
        capture = FrameCapture(enabled=self.debug)
        trigger, self._trigger = self._trigger, "timer"
        started = time.monotonic()
        self.events.emit("sync_start", trigger=trigger, connected=self.link.connected)
        try:
            async with self.link.lock:
                try:
                    metrics = await self._run_session(capture)
                finally:
                    if not self.keep_connected:
                        await self.link.drop("not_keeping")
        except Exception as err:  # noqa: BLE001 - keep setup loaded on first BLE failure
            self.events.emit(
                "sync_failed",
                trigger=trigger,
                seconds=round(time.monotonic() - started, 2),
                error_type=type(err).__name__,
                error=str(err),
            )
            self._failures += 1
            self._last_error = str(err)
            self.last_capture = capture
            await self._record_debug_entry(
                self._debug_kind(), str(err), None, capture.timed_frames()
            )
            return self._soft_fail(err)
        finally:
            await self._save_store(self.data)
        self._failures = 0
        self._last_error = None
        source, rssi = self.link.source, self.link.rssi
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
        self.events.emit(
            "sync_ok",
            trigger=trigger,
            seconds=round(time.monotonic() - started, 2),
            source=source,
            rssi=rssi,
            metrics=json_safe(
                {k: v for k, v in metrics.items() if v is not None and k != "serial_number"}
            ),
            sleep={k: v for k, v in merged.items() if str(k).startswith("sleep_")},
        )
        await self._record_debug_entry(self._debug_kind(), None, merged, capture.timed_frames())
        return merged

    async def _run_session(self, capture: FrameCapture) -> dict[str, Any]:
        """Sync over the open link, reconnecting once if it turns out to be dead."""
        while True:
            reused = self.link.connected
            session = await self.link.ensure(capture)
            try:
                return await session.run(
                    measure=self._measure_next, command=self._command_next
                )
            except Exception as err:
                self.events.emit("session_error", reused_link=reused, error=str(err))
                await self.link.drop("sync_failed")
                if not reused:
                    raise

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
        self._trigger = "measure_button"
        try:
            await self.async_refresh()
        finally:
            self._measure_next = False
        self._raise_last_error()

    async def async_send(self, command: str) -> None:
        if command.startswith("probe_"):
            self._command_next = command
            try:
                await self.async_refresh()
            finally:
                self._command_next = None
            self._raise_last_error()
            return
        started = time.monotonic()

        def _done(how: str, error: str | None = None) -> None:
            self.events.emit(
                "command",
                command=command,
                how=how,
                seconds=round(time.monotonic() - started, 2),
                error=error,
            )

        try:
            # An open link takes the command at once, even in the middle of a sync.
            if self.keep_connected and self.link.session is not None:
                try:
                    await self.link.session.send(command)
                    _done("open_link")
                    return
                except Exception as err:  # noqa: BLE001 - reconnect and resend
                    _LOGGER.debug("command on open link failed: %s", err)
            async with self.link.lock:
                if self.link.session is not None and not self.link.connected:
                    await self.link.drop("stale")
                session = await self.link.ensure(FrameCapture(enabled=self.debug))
                try:
                    await session.send(command)
                except Exception:
                    await self.link.drop("command_failed")
                    session = await self.link.ensure(FrameCapture(enabled=self.debug))
                    await session.send(command)
                finally:
                    if not self.keep_connected:
                        await self.link.drop("not_keeping")
            _done("new_link")
        except Exception as err:
            _done("failed", str(err))
            # Surfaces in the UI and stops the automation that pressed the button.
            raise HomeAssistantError(f"RingConn {command} failed: {err}") from err

    def _raise_last_error(self) -> None:
        if self._last_error:
            raise HomeAssistantError(f"RingConn sync failed: {self._last_error}")


def coordinator_debug_flag(options: dict[str, Any] | None) -> bool:
    return debug_enabled(options)
