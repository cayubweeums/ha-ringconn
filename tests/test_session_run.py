"""Session run: bond before notify, debug frames, unknown opcodes."""

from __future__ import annotations

import asyncio

import pytest

from conftest import load_module

protocol = load_module("protocol")
session_mod = load_module("session")
debug = load_module("debug")


def _xor_frame(body: bytes) -> bytes:
    return body + bytes([protocol.xor_trailer(body)])


class FakeRing:
    def __init__(
        self,
        *,
        inject_unknown: bool = False,
        pair_ok: bool = True,
        live: bool = False,
    ) -> None:
        self.order: list[str] = []
        self._cb = None
        self.inject_unknown = inject_unknown
        self.pair_ok = pair_ok
        self.live = live
        self.mode = 0x00
        self.writes: list[bytes] = []

    async def start_notify(self, _uuid, callback) -> None:
        if "pair" not in self.order:
            raise RuntimeError("Insufficient authentication")
        self.order.append("start_notify")
        self._cb = callback

    async def pair(self) -> None:
        self.order.append("pair")
        if not self.pair_ok:
            raise RuntimeError("pair failed")

    async def read_gatt_char(self, _uuid):
        return b"FR05.008"

    async def write_gatt_char(self, _uuid, frame: bytes, response: bool = True) -> None:
        self.writes.append(bytes(frame))
        self.order.append(f"write:{frame[0]:02x}")
        if self._cb is None:
            return
        opcode = frame[0]
        if frame[:2] == bytes([protocol.CMD_AUTH_CHALLENGE, 0x00]):
            self._cb(0, bytearray(_xor_frame(bytes([0x81, 0x00, 0x2A]))))
        elif frame[:2] == bytes([0x01, 0x01]):
            table = bytearray(20)
            table[0] = 0x81
            table[1] = 0x01
            self._cb(0, bytearray(_xor_frame(bytes(table[:-1]))))
        elif opcode == protocol.CMD_FETCH:
            body = bytearray(19)
            body[0] = 0x87
            body[1] = 84
            body[2] = 0x03
            body[17] = 0xFF
            self._cb(0, bytearray(_xor_frame(bytes(body))))
            if self.inject_unknown:
                self._cb(0, bytearray([0x99, 0x01, 0x02]))
        elif frame[0] == protocol.CMD_SENSOR_TEMP:
            body = bytearray(9)
            body[0] = protocol.REPLY_SENSOR_TEMP
            body[1:3] = (345).to_bytes(2, "big", signed=True)
            body[3:5] = (330).to_bytes(2, "big", signed=True)
            self._cb(0, bytearray(_xor_frame(bytes(body))))
        elif opcode == protocol.CMD_SYNC_OPEN:
            self._cb(0, bytearray(bytes.fromhex("82ff007d")))
        elif opcode == 0xD0:
            return
        elif opcode == 0x06:
            self.mode = frame[1]
            self._cb(0, bytearray(_xor_frame(bytes([0x86, 0x00]))))
        elif opcode == 0x95:
            self._notify_live()

    def _notify_live(self) -> None:
        if self._cb is None:
            return
        if self.mode == 0x02:
            body = bytearray(16)
            body[0] = 0x15
            body[1] = 0x01
            body[14] = 97
            self._cb(0, bytearray(_xor_frame(bytes(body))))
            return
        body = bytes([0x15, 0x00, 68, 0x0A, 0xB0])
        self._cb(0, bytearray(_xor_frame(body)))


def test_session_bonds_before_notify_like_local_proof() -> None:
    ring = FakeRing()
    stored: list[bytes] = []
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=stored.append
    )
    result = asyncio.run(sess.run())
    assert ring.order[0] == "pair"
    assert ring.order[1] == "start_notify"
    assert result["firmware"] == "FR05.008"
    assert result["battery"] == 84
    assert result["paired"] is True


def test_session_does_not_enable_notify_when_bond_fails() -> None:
    ring = FakeRing(pair_ok=False)
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    with pytest.raises(RuntimeError, match="LE bond failed"):
        asyncio.run(sess.run())
    assert "start_notify" not in ring.order


def test_session_debug_off_does_not_keep_frame_log() -> None:
    ring = FakeRing(inject_unknown=True)
    cap = debug.FrameCapture(enabled=False)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        capture=cap,
    )
    result = asyncio.run(sess.run())
    assert cap.frames == []
    assert result.get("debug_frame_count") in (None, 0)
    assert "debug_unknown_opcodes" not in result or not result.get("debug_unknown_opcodes")


def test_session_debug_on_records_unknown_opcode_and_hex() -> None:
    ring = FakeRing(inject_unknown=True)
    cap = debug.FrameCapture(enabled=True)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        capture=cap,
    )
    result = asyncio.run(sess.run())
    assert any(row["hex"].startswith("99") for row in cap.frames)
    assert "0x99" in cap.unknown_opcodes
    assert result["debug_frame_count"] >= 1
    assert "0x99" in (result.get("debug_unknown_opcodes") or "")


def test_plain_sync_does_not_start_live_measure() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    asyncio.run(sess.run())
    assert not any(frame[0] in (0x06, 0x95, 0xD0) for frame in ring.writes)


def test_vibrate_command_writes_the_frame_after_auth() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    asyncio.run(asyncio.wait_for(sess.run(command="vibrate"), timeout=30))
    assert protocol.VIBRATE in ring.writes


def test_vibrate_long_command_writes_the_frame_after_auth() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    asyncio.run(asyncio.wait_for(sess.run(command="vibrate_long"), timeout=30))
    assert protocol.VIBRATE_LONG in ring.writes


def test_find_command_writes_led_on_then_off() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None, find_hold_s=0.0
    )
    asyncio.run(asyncio.wait_for(sess.run(command="find"), timeout=30))
    assert protocol.LED_ON in ring.writes
    assert protocol.LED_OFF in ring.writes
    assert ring.writes.index(protocol.LED_ON) < ring.writes.index(protocol.LED_OFF)


def test_measure_session_takes_live_hr_and_spo2_then_syncs() -> None:
    ring = FakeRing(live=True)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        live_settle_s=0.0,
        live_poll_s=0.0,
        live_polls=2,
    )
    result = asyncio.run(sess.run(measure=True))
    writes = [frame[0] for frame in ring.writes]
    assert 0xD0 not in writes  # an event-log ACK, not a status check
    assert any(frame[:2] == bytes([0x06, 0x01]) for frame in ring.writes)
    assert any(frame[:2] == bytes([0x06, 0x02]) for frame in ring.writes)
    assert 0x95 in writes
    assert writes.index(0x06) < writes.index(0x02)
    assert result["heart_rate"] == 68
    assert result["spo2"] == 97
    assert result["battery"] == 84


def test_case_and_device_info_reach_the_result() -> None:
    class CasedRing(FakeRing):
        async def read_gatt_char(self, uuid):
            if uuid.startswith("00002a25"):
                return b"SN123\x00"
            if uuid.startswith("00002a27"):
                raise RuntimeError("characteristic missing")
            return b"FR05.008"

        async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
            if frame[0] != protocol.CMD_FETCH:
                await super().write_gatt_char(uuid, frame, response)
                return
            body = bytearray(19)
            body[0] = 0x87
            body[1] = 84
            body[17] = 0x80 | 55  # in case, case charging, 55 %
            self._cb(0, bytearray(_xor_frame(bytes(body))))

    result = asyncio.run(
        session_mod.RingConnSession(
            CasedRing(), address="F8:79:99:25:12:3C", persist_page=lambda _page: None
        ).run()
    )
    assert result["case_battery"] == 55
    assert result["case_charging"] is True
    assert result["serial_number"] == "SN123"
    assert result["hardware_revision"] is None


def test_case_charging_is_unknown_out_of_the_case() -> None:
    result = asyncio.run(
        session_mod.RingConnSession(
            FakeRing(), address="F8:79:99:25:12:3C", persist_page=lambda _page: None
        ).run()
    )
    assert result["case_battery"] is None
    assert result["case_charging"] is None


def test_history_page_is_on_disk_before_it_is_acked() -> None:
    page = _xor_frame(bytes([0x4C, 0x00, 0x00]) + bytes(protocol.EPOCH_LEN))

    class HistoryRing(FakeRing):
        opened = False

        async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
            if frame[0] == protocol.CMD_SYNC_OPEN and not self.opened:
                self.opened = True
                self.writes.append(bytes(frame))
                self._cb(0, bytearray(_xor_frame(bytes([0x82, 0x00]))))
                return
            if self.opened and frame[0] == protocol.CMD_FETCH and "served" not in self.order:
                self.writes.append(bytes(frame))
                self.order.append("served")
                self._cb(0, bytearray(page))
                return
            await super().write_gatt_char(uuid, frame, response)
            if frame == protocol.ACK_4C:
                self.order.append("acked")

    ring = HistoryRing()

    async def flush() -> None:
        ring.order.append("flushed")

    async def run() -> None:
        sess = session_mod.RingConnSession(
            ring,
            address="F8:79:99:25:12:3C",
            persist_page=lambda _page: None,
            flush_pages=flush,
        )
        read = sess._read
        sess._read = lambda timeout=0: read(0.01)
        await sess.run()

    asyncio.run(run())
    assert ring.order.index("flushed") < ring.order.index("acked")


def test_drain_ends_when_ring_keeps_answering_with_telemetry() -> None:
    class ChattyRing(FakeRing):
        async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
            if frame[0] == protocol.CMD_SYNC_OPEN:
                self._cb(0, bytearray(_xor_frame(bytes([0x82, 0x00]))))
                return
            await super().write_gatt_char(uuid, frame, response)

    ring = ChattyRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    asyncio.run(asyncio.wait_for(sess.run(), timeout=5))
    assert sum(frame[0] == protocol.CMD_FETCH for frame in ring.writes) < 20


def test_history_page_sent_before_the_drain_is_not_dropped() -> None:
    page = _xor_frame(bytes([0x4C, 0x00, 0x00]) + bytes(protocol.EPOCH_LEN))

    class EagerRing(FakeRing):
        async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
            if frame[0] == protocol.CMD_AUTH_CHALLENGE and len(frame) > 3:
                # Arrives while the session is still waiting for the auth table.
                self._cb(0, bytearray(page))
            await super().write_gatt_char(uuid, frame, response)

    ring = EagerRing()
    saved: list[bytes] = []
    result = asyncio.run(
        session_mod.RingConnSession(
            ring, address="F8:79:99:25:12:3C", persist_page=saved.append
        ).run()
    )
    assert saved == [page]
    assert protocol.ACK_4C in ring.writes
    assert result["history_epochs"] == 1


def test_measure_turns_the_optical_sensor_back_off() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    sess._live_settle_s = sess._live_poll_s = 0
    asyncio.run(asyncio.wait_for(sess.run(measure=True), timeout=60))
    assert protocol.PROBE_STOP in ring.writes


def test_sensor_temp_without_reply_does_not_fail_sync() -> None:
    class SilentRing(FakeRing):
        async def write_gatt_char(self, uuid, frame: bytes, response: bool = True) -> None:
            if frame[0] == protocol.CMD_SENSOR_TEMP:
                self.writes.append(bytes(frame))
                self.order.append(f"write:{frame[0]:02x}")
                return  # no reply ever comes
            await super().write_gatt_char(uuid, frame, response)

    ring = SilentRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    read = sess._read
    sess._read = lambda timeout=0: read(0.01)  # keep the test off the 8 s wait

    async def run() -> dict:
        return await asyncio.wait_for(sess.run(), timeout=5)

    result = asyncio.run(run())
    assert protocol.command_frame(protocol.CMD_SENSOR_TEMP) in ring.writes
    assert result["ntc1_temperature"] is None
    assert result["ntc2_temperature"] is None


def test_sensor_temp_reply_reaches_the_result() -> None:
    ring = FakeRing()
    sess = session_mod.RingConnSession(
        ring, address="F8:79:99:25:12:3C", persist_page=lambda _page: None
    )
    result = asyncio.run(asyncio.wait_for(sess.run(), timeout=5))
    assert protocol.command_frame(protocol.CMD_SENSOR_TEMP) in ring.writes
    assert result["ntc1_temperature"] == 34.5
    assert result["ntc2_temperature"] == 33.0


def test_leave_history_never_opens_fetches_or_acks() -> None:
    page = _xor_frame(bytes([0x4C, 0x00, 0x00]) + bytes(protocol.EPOCH_LEN))
    ring = FakeRing()
    stored: list[bytes] = []

    async def run() -> dict:
        sess = session_mod.RingConnSession(
            ring,
            address="F8:79:99:25:12:3C",
            persist_page=stored.append,
            leave_history=True,
        )
        await sess.open()
        ring._cb(0, bytearray(page))  # pushed by the ring, unasked
        read = sess._read
        sess._read = lambda timeout=0: read(0.01)
        return await sess.run(measure=True)

    result = asyncio.run(run())
    assert stored == [page]
    assert protocol.ACK_4C not in ring.writes
    assert not any(
        frame[0] in (protocol.CMD_SYNC_OPEN, protocol.CMD_FETCH, 0x06)
        for frame in ring.writes
    )
    assert protocol.command_frame(protocol.CMD_SENSOR_TEMP) in ring.writes
    assert protocol.ACK_50 not in ring.writes
    assert result["steps"] is None
