"""Protocol tests for RingConn BLE framing, auth, and history decode."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components" / "ringconn"))

from protocol import (  # noqa: E402
    ACK_4C,
    CHANNEL_ALL_DAY,
    CHANNEL_SLEEP,
    CMD_AUTH_CHALLENGE,
    CMD_FETCH,
    CURSOR_EPOCH,
    EPOCH_LEN,
    SM3_ABC,
    auth_response,
    command_frame,
    decode_epoch,
    decode_live_sample,
    decode_telemetry,
    generation_from_firmware,
    is_ringconn_name,
    persist_then_ack,
    response_ok,
    sm3,
    sync_open_frame,
    xor_trailer,
)


def test_sm3_abc_matches_gbt_32905_vector() -> None:
    assert sm3(b"abc").hex() == SM3_ABC


def test_command_frames_end_with_literal_zero_not_xor() -> None:
    frame = command_frame(CMD_AUTH_CHALLENGE)
    assert frame == bytes([0x01, 0x00, 0x00])
    fetch = command_frame(CMD_FETCH)
    assert fetch == bytes([0x07, 0x00, 0x00])
    assert fetch[-1] == 0x00


def test_response_xor_trailer_validates() -> None:
    body = bytes([0x81, 0x00, 0x2A])
    frame = body + bytes([xor_trailer(body)])
    assert response_ok(frame)
    assert not response_ok(body + bytes([0x00]))


def test_end_of_history_0x50_does_not_require_xor() -> None:
    assert response_ok(bytes([0x50, 0x0C, 0x22, 0x99, 0xC8]), allow_no_xor=True)


def test_auth_response_uses_mac_xor_and_sm3_tail() -> None:
    mac = bytes.fromhex("F8799925123C")
    challenge = 0x2A
    resp = auth_response(mac, challenge)
    assert resp[0:2] == bytes([0x01, 0x01])
    assert resp[-1] == 0x00
    v = mac[3] ^ mac[4] ^ mac[5]
    digest = sm3(bytes([v, challenge]))
    assert resp[2:5] == digest[29:32]


def test_sync_open_encodes_channel_and_big_endian_cursor() -> None:
    frame = sync_open_frame(0x0C2298C3, CHANNEL_SLEEP)
    assert frame == bytes([0x02, 0x00, 0x0C, 0x22, 0x98, 0xC3, 0x00, 0x01, 0x00])
    all_day = sync_open_frame(1, CHANNEL_ALL_DAY)
    assert all_day == bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01, CHANNEL_ALL_DAY, 0x01, 0x00])
    assert CURSOR_EPOCH == 1577808000


def test_decode_epoch_reads_hr_hrv_rr_spo2() -> None:
    rec = bytearray(EPOCH_LEN)
    rec[0:4] = (0x0C2298C3).to_bytes(4, "big")
    rec[4] = 68
    rec[5] = 42
    rec[6] = 8
    rec[7] = 128  # 16.0 brpm if /8
    rec[8] = 97
    rec[9] = 0x0A
    epoch = decode_epoch(bytes(rec))
    assert epoch["heart_rate"] == 68
    assert epoch["hrv_rmssd"] == 42
    assert epoch["respiratory_rate"] == 16.0
    assert epoch["spo2"] == 97
    assert epoch["counter"] == 0x0C2298C3


def test_decode_epoch_treats_low_hr_as_unmeasured() -> None:
    rec = bytearray(EPOCH_LEN)
    rec[4] = 8
    rec[5] = 0
    epoch = decode_epoch(bytes(rec))
    assert epoch["heart_rate"] is None
    assert epoch["hrv_rmssd"] is None


def test_decode_epoch_ignores_activity_layout_tags_as_spo2() -> None:
    rec = bytearray(EPOCH_LEN)
    rec[4] = 72
    rec[8] = 0x12
    epoch = decode_epoch(bytes(rec))
    assert epoch["heart_rate"] == 72
    assert epoch["spo2"] is None


def test_decode_telemetry_reads_battery_steps_and_skin_temp() -> None:
    body = bytearray(19)
    body[0] = 0x87
    body[1] = 81
    body[2] = 0x03
    body[4:6] = (1234).to_bytes(2, "big")
    body[6:8] = (326).to_bytes(2, "big", signed=True)
    body[8:10] = (331).to_bytes(2, "big", signed=True)
    body[14:16] = (4196).to_bytes(2, "big")
    body[17] = 0xFF
    frame = bytes(body) + bytes([xor_trailer(bytes(body))])
    tel = decode_telemetry(frame)
    assert tel["battery"] == 81
    assert tel["steps"] == 1234
    assert tel["skin_temperature"] == 32.6
    assert tel["battery_mv"] == 4196
    assert tel["in_case"] is False


def test_decode_telemetry_returns_work_mode() -> None:
    body = bytearray(19)
    body[0] = 0x87
    body[2] = 0x04  # on charger
    frame = bytes(body) + bytes([xor_trailer(bytes(body))])
    assert decode_telemetry(frame)["work_mode"] == 4


def test_persist_then_ack_writes_before_returning_ack() -> None:
    stored: list[bytes] = []

    def persist(page: bytes) -> None:
        stored.append(page)

    page = bytes([0x4C, 0x00, 0x00])
    ack = persist_then_ack(page, persist)
    assert stored == [page]
    assert ack == ACK_4C


def test_decode_live_hr_reads_byte_2_and_rejects_warmup() -> None:
    locked = bytes([0x15, 0x00, 68, 0x0A, 0xB0])
    locked_frame = locked + bytes([xor_trailer(locked)])
    assert decode_live_sample(locked_frame)["heart_rate"] == 68
    warmup = bytes([0x15, 0x00, 8, 0x0A, 0xB0])
    warmup_frame = warmup + bytes([xor_trailer(warmup)])
    assert decode_live_sample(warmup_frame)["heart_rate"] is None


def test_decode_live_spo2_reads_byte_14() -> None:
    body = bytearray(16)
    body[0] = 0x15
    body[1] = 0x01
    body[14] = 97
    frame = bytes(body) + bytes([xor_trailer(bytes(body))])
    sample = decode_live_sample(frame)
    assert sample["spo2"] == 97
    assert sample.get("heart_rate") is None


def test_ringconn_name_and_gen3_validation() -> None:
    assert is_ringconn_name("RingConn Gen3-123C")
    assert is_ringconn_name("RingConn Gen2-03AD")
    assert not is_ringconn_name("TK5")
    assert generation_from_firmware("FR05.011") == "gen3"
    assert generation_from_firmware("FR02.018") == "gen2"
    assert generation_from_firmware("FR04.009") == "gen2_air"
