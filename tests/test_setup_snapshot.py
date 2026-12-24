"""First BLE poll must not raise, or HA setup stays spinning / setup_error."""

from __future__ import annotations

from conftest import load_module

snapshot = load_module("snapshot")


def test_first_failed_poll_returns_snapshot_instead_of_raising() -> None:
    data = snapshot.failure_snapshot(None, RuntimeError("connect timeout"), debug=False)
    assert data["debug_sync_ok"] is False
    assert data["last_error"] == "connect timeout"
    assert "debug_last_error" not in data


def test_failed_poll_keeps_last_good_metrics() -> None:
    prior = {"battery": 84, "firmware": "FR05.008"}
    data = snapshot.failure_snapshot(prior, RuntimeError("notify cancelled"), debug=False)
    assert data["battery"] == 84
    assert data["firmware"] == "FR05.008"
    assert data["debug_sync_ok"] is False


def test_debug_failure_includes_debug_last_error() -> None:
    data = snapshot.failure_snapshot({}, RuntimeError("rssi gate"), debug=True)
    assert data["debug_sync_ok"] is False
    assert data["debug_last_error"] == "rssi gate"
