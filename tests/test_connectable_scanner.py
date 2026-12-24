"""GATT must use a connectable scanner, not the non-connectable host radio."""

from __future__ import annotations

from pathlib import Path

COORDINATOR = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "ringconn"
    / "coordinator.py"
)


def test_coordinator_resolves_connectable_scanners_before_connect() -> None:
    source = COORDINATOR.read_text(encoding="utf-8")
    assert "async_scanner_devices_by_address" in source
    assert "connectable=True" in source
