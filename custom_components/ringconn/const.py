"""Constants for the RingConn integration."""

from __future__ import annotations

from datetime import timedelta

from datetime import datetime, time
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
CONF_SLEEP_START = "sleep_start"
DEFAULT_SLEEP_START = "22:00"
CONF_SLEEP_END = "sleep_end"
DEFAULT_SLEEP_END = "07:00"
CONF_SLEEP_SCAN_INTERVAL = "sleep_scan_interval"
DEFAULT_SLEEP_SCAN_INTERVAL_MIN = 30
CONF_STEP_SYNC = "step_sync"
DEFAULT_STEP_SYNC = True
CONF_LEAVE_HISTORY = "leave_history"
DEFAULT_LEAVE_HISTORY = False
CONF_KEEP_CONNECTED = "keep_connected"
DEFAULT_KEEP_CONNECTED = True
# Idle traffic on an open link; other ring apps use 3 minutes while awake.
KEEPALIVE_INTERVAL = timedelta(minutes=3)
# Wait before reconnecting after the link drops.
RECONNECT_DELAY_S = 30
# Delays before retrying after the 1st, 2nd and later failed syncs.
RETRY_S = (60, 120, 300)


def parse_time_of_day(value: Any) -> time | None:
    """Return a local clock time from 'HH:MM'/'HH:MM:SS', time or dict input."""
    if isinstance(value, datetime):
        return value.time()
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        parts = value.strip().split(":")
        if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
            return None
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        try:
            return time(hour=hour, minute=minute, second=second)
        except ValueError:
            return None
    if isinstance(value, dict):
        try:
            return time(
                hour=int(value.get("hour", 0)),
                minute=int(value.get("minute", 0)),
                second=int(value.get("second", 0)),
            )
        except (TypeError, ValueError):
            return None
    return None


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


def sleep_scan_interval_minutes(options: dict[str, Any] | None) -> int:
    """Return the in-sleep poll interval in minutes from integration options."""
    if not options:
        return DEFAULT_SLEEP_SCAN_INTERVAL_MIN
    raw = options.get(CONF_SLEEP_SCAN_INTERVAL, DEFAULT_SLEEP_SCAN_INTERVAL_MIN)
    try:
        minutes = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_SLEEP_SCAN_INTERVAL_MIN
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
