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
CONF_KEEP_HISTORY_FOREVER = "keep_history_forever"
CONF_HISTORY_RETENTION_DAYS = "history_retention_days"
DEFAULT_HISTORY_RETENTION_DAYS = 90
MAX_HISTORY_RETENTION_DAYS = 3650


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


def history_retention_days(options: dict[str, Any] | None) -> int | None:
    """Days of sleep history to keep, or None to keep it forever."""
    options = options or {}
    if options.get(CONF_KEEP_HISTORY_FOREVER):
        return None
    try:
        days = int(options.get(CONF_HISTORY_RETENTION_DAYS, DEFAULT_HISTORY_RETENTION_DAYS))
    except (TypeError, ValueError):
        return DEFAULT_HISTORY_RETENTION_DAYS
    return max(1, min(MAX_HISTORY_RETENTION_DAYS, days))
