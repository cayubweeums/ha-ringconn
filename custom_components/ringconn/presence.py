"""Reconnect as soon as the ring is heard again, and note what it broadcasts."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import MIN_CONNECT_RSSI, RETRY_S
from .eventlog import EventLog

# Unheard this long, then heard again: it came back, so try at once.
REAPPEAR_GAP_S = 60
# Floor between attempts when it has just come back, and while it stays in range.
REAPPEAR_COOLDOWN_S = 10
PRESENT_COOLDOWN_S = 30
# An unchanged broadcast is written down at most this often per adapter.
LOG_EVERY_S = 60


class ReconnectPolicy:
    """Decide whether a broadcast should start a connection. Pure."""

    def __init__(self) -> None:
        self._heard: float | None = None
        self._tried: float | None = None
        self._returned = False

    def heard(self, now: float, rssi: int | None, failures: int) -> bool:
        if self._heard is None or now - self._heard > REAPPEAR_GAP_S:
            self._returned = True
        self._heard = now
        if rssi is not None and rssi < MIN_CONNECT_RSSI:
            return False
        if self._returned:
            wait = REAPPEAR_COOLDOWN_S
        elif failures:
            # Present but failing: back off like the timed retries do.
            wait = RETRY_S[min(failures, len(RETRY_S)) - 1]
        else:
            wait = PRESENT_COOLDOWN_S
        if self._tried is not None and now - self._tried < wait:
            return False
        self._tried, self._returned = now, False
        return True


def advertisement_fields(info: Any) -> dict[str, Any]:
    return {
        "source": getattr(info, "source", None),
        "rssi": getattr(info, "rssi", None),
        "name": getattr(info, "name", None),
        "connectable": getattr(info, "connectable", None),
        "manufacturer_data": {
            str(k): bytes(v).hex()
            for k, v in (getattr(info, "manufacturer_data", None) or {}).items()
        },
        "service_data": {
            str(k): bytes(v).hex()
            for k, v in (getattr(info, "service_data", None) or {}).items()
        },
        "service_uuids": list(getattr(info, "service_uuids", None) or []),
        "raw": bytes(getattr(info, "raw", None) or b"").hex(),
    }


class RingWatch:
    """Listen for one ring's broadcasts."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        address: str,
        log: EventLog,
        state: Callable[[], tuple[bool, bool, int]],
        reconnect: Callable[[], None],
    ) -> None:
        self._hass = hass
        self._address = address
        self._log = log
        self._state = state  # (wants a connection, connected, failed syncs)
        self._reconnect = reconnect
        self._policy = ReconnectPolicy()
        self._logged: dict[Any, tuple[float, dict]] = {}
        self.every_packet = False

    def start(self) -> Callable[[], None]:
        cancel = [self._subscribe()]
        cancel.append(
            bluetooth.async_track_unavailable(
                self._hass, self._unavailable, self._address, connectable=True
            )
        )

        def _stop() -> None:
            for unsubscribe in cancel:
                unsubscribe()

        return _stop

    def _subscribe(self) -> Callable[[], None]:
        # Home Assistant's own callback only fires when the broadcast changes.
        # Newer habluetooth can report every packet, which is what notices an
        # unchanged ring coming back into range.
        try:
            from habluetooth import get_manager

            register = get_manager().async_register_advertisement_callback
            cancel = register(self._advertisement, self._address)
            self.every_packet = True
            return cancel
        except (ImportError, AttributeError, RuntimeError):
            return bluetooth.async_register_callback(
                self._hass,
                lambda info, _change: self._advertisement(info),
                {"address": self._address, "connectable": True},
                bluetooth.BluetoothScanningMode.ACTIVE,
            )

    def link_dropped(self) -> None:
        """Without per-packet reports, make the next broadcast count as news."""
        if not self.every_packet:
            bluetooth.async_clear_advertisement_history(self._hass, self._address)

    @callback
    def _advertisement(self, info: Any) -> None:
        now = time.monotonic()
        wanted, connected, failures = self._state()
        if self._log.enabled:
            self._record(now, info, connected)
        if not getattr(info, "connectable", True):
            return
        if not self._policy.heard(now, getattr(info, "rssi", None), failures):
            return
        if wanted and not connected:
            self._log.emit("advert_reconnect", source=info.source, rssi=info.rssi)
            self._reconnect()

    def _record(self, now: float, info: Any, connected: bool) -> None:
        fields = advertisement_fields(info)
        # raw can alternate between packets, so it does not count as a change.
        content = {k: v for k, v in fields.items() if k not in ("rssi", "raw")}
        last = self._logged.get(fields["source"])
        if last and last[1] == content and now - last[0] < LOG_EVERY_S:
            return
        self._logged[fields["source"]] = (now, content)
        self._log.emit("advert", while_connected=connected, **fields)

    @callback
    def _unavailable(self, info: Any) -> None:
        self._logged.clear()
        self._log.emit("unavailable", source=getattr(info, "source", None))


def adapter_snapshot(hass: HomeAssistant, address: str) -> list[dict[str, Any]]:
    """Every adapter that hears the ring now, with signal and free slots."""
    rows = []
    for row in bluetooth.async_scanner_devices_by_address(hass, address, connectable=True):
        scanner = row.scanner
        allocations = getattr(scanner, "get_allocations", lambda: None)()
        rows.append(
            {
                "source": getattr(scanner, "source", None),
                "name": getattr(scanner, "name", None),
                "rssi": getattr(row.advertisement, "rssi", None),
                "free_slots": getattr(allocations, "free", None),
                "slots": getattr(allocations, "slots", None),
            }
        )
    return rows
