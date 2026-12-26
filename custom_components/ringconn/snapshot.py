"""Coordinator failure snapshot. First poll must not raise."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def last_sync_now() -> datetime:
    """Timezone-aware UTC datetime for the last_sync timestamp sensor."""
    return datetime.now(timezone.utc)


def timestamp_native_value(value: Any) -> Any:
    """HA timestamp sensors reject ISO strings; coerce leftover last-good snapshots."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return value


# Only meaningful while the ring is being polled; never carry across a reload.
_VOLATILE_KEYS = ("sleep_in_progress", "ble_rssi", "ble_source", "last_error")


def restorable(data: dict[str, Any] | None) -> dict[str, Any]:
    """Return the last readings worth showing again after a reload or update."""
    return {
        key: value
        for key, value in (data or {}).items()
        if value is not None
        and key not in _VOLATILE_KEYS
        and not key.startswith("debug_")
    }


def failure_snapshot(
    prior: dict[str, Any] | None,
    err: BaseException,
    *,
    debug: bool,
) -> dict[str, Any]:
    data = dict(prior or {})
    data["debug_sync_ok"] = False
    data["last_error"] = str(err)
    if debug:
        data["debug_last_error"] = str(err)
    return data
