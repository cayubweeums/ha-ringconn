"""Reconnecting when the ring is heard again."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant

from custom_components.ringconn.presence import ReconnectPolicy
from tests.test_link import ADDRESS, LINK, Ring, Scanner, _coordinator, rings  # noqa: F401


def _advert(rssi: int = -60, **data) -> SimpleNamespace:
    return SimpleNamespace(
        source="proxy",
        rssi=rssi,
        name="RingConn",
        connectable=True,
        manufacturer_data=data.get("manufacturer_data", {}),
        service_data={},
        service_uuids=[],
    )


def test_returning_ring_is_tried_at_once() -> None:
    policy = ReconnectPolicy()
    assert policy.heard(1000, -60, failures=3)
    assert not policy.heard(1005, -60, failures=3)
    # Silent for a while, then back: the failure backoff does not apply.
    assert policy.heard(1100, -60, failures=3)


def test_present_ring_backs_off_after_failures() -> None:
    policy = ReconnectPolicy()
    tried = [t for t in range(0, 601, 5) if policy.heard(t, -60, failures=3)]
    assert tried == [0, 300, 600]
    healthy = ReconnectPolicy()
    assert [t for t in range(0, 61, 5) if healthy.heard(t, -60, 0)] == [0, 30, 60]


def test_weak_signal_waits() -> None:
    policy = ReconnectPolicy()
    assert not policy.heard(0, -99, 0)
    assert policy.heard(2, -70, 0)


async def test_broadcast_reconnects_and_is_logged(
    hass: HomeAssistant, rings, tmp_path, enable_bluetooth  # noqa: F811
) -> None:
    hass.config.config_dir = str(tmp_path)
    coordinator = _coordinator(hass, debug=True)
    heard = []

    def _register(callback, address):
        heard.append(callback)
        return lambda: None

    manager = SimpleNamespace(async_register_advertisement_callback=_register)
    with patch("habluetooth.get_manager", return_value=manager, create=True), patch(
        "custom_components.ringconn.presence.bluetooth.async_track_unavailable",
        return_value=lambda: None,
    ), patch(f"{LINK}.adapter_snapshot", return_value=[]):
        stop = coordinator.async_start_watch()
        rings.append(Ring(Scanner("proxy")))
        heard[0](_advert(manufacturer_data={65535: b"\x01\x02"}))
        await hass.async_block_till_done()
        assert coordinator.link.connected
        await coordinator.async_close()
        stop()

    (path,) = (tmp_path / "ringconn_logs").glob("*.jsonl")
    assert "serial_number" not in path.read_text()
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    kinds = {row["kind"] for row in rows}
    assert {
        "start",
        "advert",
        "advert_reconnect",
        "sync_start",
        "connect_attempt",
        "gatt_connected",
        "pair",
        "session_open",
        "connected",
        "frame",
        "sync_ok",
        "disconnected",
    } <= kinds
    assert next(r for r in rows if r["kind"] == "advert")["manufacturer_data"] == {"65535": "0102"}
    assert next(r for r in rows if r["kind"] == "sync_start")["trigger"] == "advertisement"
