"""last_sync is a HA timestamp sensor: native value must be a datetime."""

from __future__ import annotations

from datetime import datetime

from conftest import load_module

snapshot = load_module("snapshot")


def test_last_sync_now_is_timezone_aware_datetime() -> None:
    value = snapshot.last_sync_now()
    assert isinstance(value, datetime)
    assert value.tzinfo is not None


def test_timestamp_native_value_parses_iso_string_from_old_snapshot() -> None:
    raw = "2026-12-24T23:32:52.360053+00:00"
    value = snapshot.timestamp_native_value(raw)
    assert isinstance(value, datetime)
    assert value.tzinfo is not None
    assert value == datetime.fromisoformat(raw)
