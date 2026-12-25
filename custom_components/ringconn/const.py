"""Constants for the RingConn integration."""

from __future__ import annotations

from typing import Any

DOMAIN = "ringconn"
DEFAULT_NAME = "RingConn"
DEFAULT_SCAN_INTERVAL_MIN = 15
MIN_SCAN_INTERVAL_MIN = 5
MAX_SCAN_INTERVAL_MIN = 180
MIN_CONNECT_RSSI = -90
VALIDATED_GENERATION = "gen3"
CONF_DEBUG = "debug"
CONF_SCAN_INTERVAL = "scan_interval"


def scan_interval_minutes(options: dict[str, Any] | None) -> int:
    """Return the poll interval in minutes from integration options."""
    if not options:
        return DEFAULT_SCAN_INTERVAL_MIN
    raw = options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MIN)
    try:
        minutes = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_SCAN_INTERVAL_MIN
    return max(MIN_SCAN_INTERVAL_MIN, min(MAX_SCAN_INTERVAL_MIN, minutes))
