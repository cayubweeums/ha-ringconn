"""Load the integration in a real Home Assistant core against a fake ring.

Skipped unless pytest-homeassistant-custom-component is installed:
    pip install pytest-homeassistant-custom-component bleak-retry-connector
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

import custom_components  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from conftest import load_module  # noqa: E402
from test_session_run import FakeRing, _xor_frame  # noqa: E402

protocol = load_module("protocol")
# The HA test plugin ships its own `custom_components` package; add ours to it.
custom_components.__path__.append(str(Path(__file__).resolve().parents[1] / "custom_components"))

ADDRESS = "F8:79:99:25:12:3C"
COORDINATOR = "custom_components.ringconn.coordinator"


def _page(night_start: int, epochs: int = 40) -> bytes:
    """One history page of sleeping epochs with HRV, SpO2 and breathing rate."""
    records = bytearray()
    for index in range(epochs):
        record = bytearray(protocol.EPOCH_LEN)
        counter = night_start - protocol.COUNTER_EPOCH + index * 150
        record[0:4] = counter.to_bytes(4, "big")
        record[4] = 50 + index % 15
        record[5] = 40
        record[6] = 90
        record[7] = 14 * 8
        record[8] = 96
        record[10:15] = bytes([1] * 5)
        records += record
    return _xor_frame(bytes([0x4C, 0x00, 0x00]) + bytes(records))


class SleepyRing(FakeRing):
    """The session-test ring, plus one night of history and a step count."""

    def __init__(self, page: bytes) -> None:
        super().__init__()
        self.page: bytes | None = page

    async def disconnect(self) -> None:
        return None

    async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
        if frame[0] == protocol.CMD_SYNC_OPEN and self.page is not None:
            page, self.page = self.page, None
            self._cb(0, bytearray(page))
        elif frame[0] == protocol.CMD_FETCH:
            body = bytearray(19)
            body[0] = 0x87
            body[1] = 80
            body[4:6] = (300).to_bytes(2, "big")
            body[17] = 0xFF
            self._cb(0, bytearray(_xor_frame(bytes(body))))
        else:
            await super().write_gatt_char(uuid, frame, response)


@pytest.fixture
def fake_ring():
    ring = SleepyRing(_page(int(time.time()) - 4 * 3600))

    async def _connect(*_args, **_kwargs):
        return ring

    with (
        patch("custom_components.ringconn.link._connectable_ble_device", return_value=(object(), "proxy", -60)),
        patch("custom_components.ringconn.link.establish_connection", _connect),
        patch("custom_components.ringconn.session._NOTIFY_WAIT", 0.01),
    ):
        yield ring


def _state(hass: HomeAssistant, key: str) -> str:
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    for platform in ("sensor", "binary_sensor"):
        entity_id = registry.async_get_entity_id(platform, "ringconn", f"{ADDRESS}_{key}")
        if entity_id:
            return hass.states.get(entity_id).state
    raise AssertionError(f"no entity for {key}")


async def test_debug_on_logs_syncs_and_probes(
    hass: HomeAssistant, enable_custom_integrations, mock_bluetooth, fake_ring
) -> None:
    entry = MockConfigEntry(
        domain="ringconn",
        data={"address": ADDRESS, "name": "RingConn"},
        options={"debug": True},
        unique_id=ADDRESS,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    with patch(
        "custom_components.ringconn.session.RingConnSession._run_probe"
    ) as probe:
        await coordinator.async_send("probe_accel")
    await hass.async_block_till_done()
    probe.assert_called_once_with("accel")

    entries = coordinator.debug_log.entries
    assert [e["kind"] for e in entries][-1] == "probe_accel"
    assert {e["error"] for e in entries} == {None}
    assert entries[-1]["frames"]
    assert int(_state(hass, "debug_log")) == len(entries)

    from custom_components.ringconn.diagnostics import async_get_config_entry_diagnostics

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    size = len(json.dumps(diagnostics["debug_log"]))
    print("entries", len(entries), "bytes", size, "keys", sorted(entries[-1]["metrics"]))

    # The log has its own store and comes back after a reload.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.debug_log.entries) >= len(entries)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_sync_publishes_sleep_and_survives_reload(
    hass: HomeAssistant, enable_custom_integrations, mock_bluetooth, fake_ring
) -> None:
    entry = MockConfigEntry(
        domain="ringconn", data={"address": ADDRESS, "name": "RingConn"}, unique_id=ADDRESS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert float(_state(hass, "last_sleep_duration")) > 60
    assert float(_state(hass, "sleep_deep")) > 0
    assert _state(hass, "sleep_start") != "unknown"
    assert int(_state(hass, "hrv_rmssd")) == 40
    assert float(_state(hass, "respiratory_rate")) == 14
    assert int(_state(hass, "steps")) == 300

    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    for platform, key in (
        ("sensor", "work_mode"),
        ("sensor", "history_confidence"),
        ("sensor", "history_counter"),
        ("button", "vibrate"),
        ("button", "vibrate_long"),
        ("button", "find_ring"),
    ):
        assert registry.async_get_entity_id(platform, "ringconn", f"{ADDRESS}_{key}"), key

    before = {key: _state(hass, key) for key in ("last_sleep_duration", "steps", "hrv_rmssd")}
    with patch("custom_components.ringconn.link._connectable_ble_device", return_value=(None, None, None)):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert {key: _state(hass, key) for key in before} == before
        # The raw pages refill the estimator, so a night keeps growing.
        assert len(entry.runtime_data._epochs) == 40

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"debug": False, "scan_interval": 15, "keep_history_forever": True,
         "history_retention_days": 90},
    )
    await hass.async_block_till_done()
    assert entry.options["keep_history_forever"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)
