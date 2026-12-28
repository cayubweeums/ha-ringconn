"""The Bluetooth link to the ring: connect, fail over between adapters, stay up."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import MIN_CONNECT_RSSI
from .debug import FrameCapture
from .eventlog import EventLog
from .presence import adapter_snapshot
from .session import RingConnSession

_LOGGER = logging.getLogger(__name__)
# Whole connect + pair + auth attempts, each free to land on another adapter.
ATTEMPTS = 3
# Enough to outrank any signal-strength gap in habluetooth's path score.
_PENALTY = 3


def _connectable_ble_device(hass: HomeAssistant, address: str):
    """Return the BLE device from the strongest connectable scanner that heard it."""
    rows = bluetooth.async_scanner_devices_by_address(hass, address, connectable=True)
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


def penalize(scanner: Any, address: str) -> None:
    """Make Home Assistant prefer another adapter for this ring next time.

    Home Assistant picks the adapter itself, and counts a connection as a
    success before pairing has run, so an adapter that connects but cannot
    pair would be chosen forever. Recording failures against it moves it down
    the list until it connects cleanly again.
    """
    add = getattr(scanner, "_add_connecting", None)
    finish = getattr(scanner, "_finished_connecting", None)
    if not callable(add) or not callable(finish):
        return
    for _ in range(_PENALTY):
        add(address)
        finish(address, False)


class RingLink:
    """One ring, at most one GATT connection. Callers hold ``lock``."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        address: str,
        name: str,
        persist_page: Callable[[bytes], None],
        flush_pages: Callable[..., Any],
        on_change: Callable[[], None],
        on_drop: Callable[[], None],
        log: EventLog,
        leave_history: bool = False,
    ) -> None:
        self._hass = hass
        self._leave_history = leave_history
        self._address = address
        self._name = name
        self._persist_page = persist_page
        self._flush_pages = flush_pages
        self._on_change = on_change
        self._on_drop = on_drop
        self._log = log
        self._since = 0.0
        self._client: Any = None
        self.session: RingConnSession | None = None
        self.source: str | None = None
        self.rssi: int | None = None
        self.lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self.session is not None and bool(
            getattr(self._client, "is_connected", False)
        )

    async def ensure(self, capture: FrameCapture) -> RingConnSession:
        """Return a paired, authenticated session, connecting if needed."""
        if self.connected:
            assert self.session is not None
            self.session.capture = capture
            return self.session
        await self.drop("stale")
        error: Exception | None = None
        for attempt in range(1, ATTEMPTS + 1):
            started = time.monotonic()
            if self._log.enabled:
                self._log.emit(
                    "connect_attempt",
                    attempt=attempt,
                    adapters=adapter_snapshot(self._hass, self._address),
                )
            try:
                return await self._connect(capture)
            except Exception as err:  # noqa: BLE001 - try again, maybe elsewhere
                error = err
                self._log.emit(
                    "connect_failed",
                    attempt=attempt,
                    seconds=round(time.monotonic() - started, 2),
                    error_type=type(err).__name__,
                    error=str(err),
                )
                _LOGGER.debug("connect attempt %s failed: %s", attempt, err)
                if self._hass.is_stopping:
                    break
        assert error is not None
        raise error

    async def _connect(self, capture: FrameCapture) -> RingConnSession:
        ble_device, source, rssi = _connectable_ble_device(self._hass, self._address)
        if ble_device is None:
            raise RuntimeError(
                f"RingConn {self._address} not seen by any connectable Bluetooth adapter/proxy"
            )
        if rssi is not None and rssi < MIN_CONNECT_RSSI:
            raise RuntimeError(
                f"RingConn {self._address} RSSI {rssi} dBm below {MIN_CONNECT_RSSI}"
            )
        started = time.monotonic()
        client = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            self._name,
            disconnected_callback=self._disconnected,
            max_attempts=2,
            ble_device_callback=lambda: _connectable_ble_device(
                self._hass, self._address
            )[0],
        )
        # The adapter Home Assistant actually used, which may not be the strongest.
        scanner = getattr(client, "_connected_scanner", None)
        used = getattr(scanner, "source", None) or source
        self._log.emit(
            "gatt_connected",
            source=used,
            seconds=round(time.monotonic() - started, 2),
            mtu=getattr(client, "mtu_size", None),
        )
        session = RingConnSession(
            client,
            log=self._log,
            address=self._address,
            persist_page=self._persist_page,
            flush_pages=self._flush_pages,
            capture=capture,
            leave_history=self._leave_history,
        )
        try:
            await session.open()
        except BaseException as err:
            self._log.emit("open_failed", source=used, error=str(err))
            if isinstance(err, Exception):
                penalize(scanner, self._address)
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise
        self._client, self.session = client, session
        self.source = used
        self.rssi = rssi
        self._since = time.monotonic()
        self._log.emit(
            "connected", source=used, rssi=rssi, seconds=round(self._since - started, 2)
        )
        _LOGGER.info("connected %s source=%s rssi=%s", self._address, self.source, rssi)
        self._on_change()
        return session

    async def drop(self, reason: str) -> None:
        client, self._client, self.session = self._client, None, None
        if client is None:
            return
        self._log_disconnect(reason)
        # A failed disconnect must not throw away a finished sync.
        with contextlib.suppress(Exception):
            await client.disconnect()
        self._on_change()

    def _disconnected(self, client: Any) -> None:
        """The ring or proxy dropped us; our own disconnects clear _client first."""
        if client is not self._client:
            return
        self._client, self.session = None, None
        self._log_disconnect("ring_or_adapter")
        _LOGGER.debug("link to %s dropped", self._address)
        self._on_change()
        self._on_drop()

    def _log_disconnect(self, reason: str) -> None:
        self._log.emit(
            "disconnected",
            source=self.source,
            reason=reason,
            held_s=round(time.monotonic() - self._since, 1),
        )
