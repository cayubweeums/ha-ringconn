"""An integration update reloads the entry; sensors must not reset to unknown."""

from __future__ import annotations

from conftest import load_module

snapshot = load_module("snapshot")


def test_last_readings_survive_reload() -> None:
    data = {"battery": 91, "steps": 0, "charging": False, "last_sleep_duration": 420.0}
    assert snapshot.restorable(data) == data


def test_volatile_and_debug_values_are_not_restored() -> None:
    data = {
        "battery": 91,
        "hrv_rmssd": None,
        "sleep_in_progress": True,
        "ble_rssi": -84,
        "last_error": "boom",
        "debug_last_rx": "82ff007d",
    }
    assert snapshot.restorable(data) == {"battery": 91}


def test_nothing_stored_yet() -> None:
    assert snapshot.restorable(None) == {}
