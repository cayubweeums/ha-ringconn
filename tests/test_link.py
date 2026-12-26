"""The held link: adapter failover, reuse, reconnect and commands."""

from __future__ import annotations

from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.ringconn import protocol
from custom_components.ringconn.coordinator import RingConnCoordinator
from tests.test_session_run import FakeRing

ADDRESS = "F8:79:99:25:12:3C"
LINK = "custom_components.ringconn.link"


class Scanner:
    def __init__(self, source: str) -> None:
        self.source = source
        self.failures = 0

    def _add_connecting(self, address: str) -> None:
        pass

    def _finished_connecting(self, address: str, connected: bool) -> None:
        self.failures += not connected


class Ring(FakeRing):
    def __init__(self, scanner: Scanner, *, bonds: bool = True) -> None:
        super().__init__()
        self._connected_scanner = scanner
        self.is_connected = True
        self.bonds = bonds
        self.auths = 0

    async def disconnect(self) -> None:
        self.is_connected = False

    async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
        if not self.bonds or not self.is_connected:
            raise RuntimeError("Insufficient authentication")
        self.auths += frame[0] == protocol.CMD_AUTH_CHALLENGE and len(frame) > 3
        await super().write_gatt_char(uuid, frame, response)


@pytest.fixture
def rings():
    """Connections are handed out in order from this list."""
    queue: list[Ring] = []

    async def _connect(*_args, **_kwargs):
        return queue.pop(0)

    with (
        patch(f"{LINK}._connectable_ble_device", return_value=(object(), "hci0", -60)),
        patch(f"{LINK}.establish_connection", _connect),
        patch("custom_components.ringconn.session._NOTIFY_WAIT", 0.01),
    ):
        yield queue


def _coordinator(hass: HomeAssistant, **options) -> RingConnCoordinator:
    return RingConnCoordinator(hass, address=ADDRESS, name="ring", **options)


async def test_pairing_failure_moves_to_another_adapter(hass, rings) -> None:
    bad, good = Scanner("hci0"), Scanner("proxy")
    rings.extend([Ring(bad, bonds=False), Ring(good)])
    coordinator = _coordinator(hass)
    await coordinator.async_refresh()
    assert coordinator.data["last_sync"]
    assert coordinator.link.source == "proxy"
    assert bad.failures > 0 and good.failures == 0
    await coordinator.async_close()


async def test_link_is_reused_then_rebuilt_after_a_drop(hass, rings) -> None:
    first, second = Ring(Scanner("a")), Ring(Scanner("b"))
    rings.extend([first, second])
    coordinator = _coordinator(hass)
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    await coordinator.async_send("vibrate")
    assert first.auths == 1 and coordinator.link.connected
    assert protocol.VIBRATE in first.writes
    first.is_connected = False
    await coordinator.async_send("vibrate")
    assert protocol.VIBRATE in second.writes
    await coordinator.async_close()
    assert not second.is_connected


async def test_connects_per_sync_when_not_kept(hass, rings) -> None:
    ring = Ring(Scanner("a"))
    rings.append(ring)
    coordinator = _coordinator(hass, keep_connected=False)
    await coordinator.async_refresh()
    assert coordinator.data["last_sync"]
    assert not ring.is_connected and not coordinator.link.connected


async def test_failures_retry_sooner_and_surface_on_buttons(hass, rings) -> None:
    rings.extend(Ring(Scanner("a"), bonds=False) for _ in range(9))
    coordinator = _coordinator(hass, step_sync=False, scan_interval_min=60)
    await coordinator.async_refresh()
    assert coordinator.update_interval.total_seconds() == 60
    with pytest.raises(HomeAssistantError):
        await coordinator.async_measure_and_sync()
    with pytest.raises(HomeAssistantError):
        await coordinator.async_send("vibrate")
    await coordinator.async_close()
