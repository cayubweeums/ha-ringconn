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
    ACK_47,
    ACK_4E,
    ACK_50,
    COUNTER_EPOCH,
    CURSOR_EPOCH,
    EPOCH_LEN,
    PROBE_STOP,
    RECORD_47,
    RECORD_4C,
    SM3_ABC,
    VIBRATE,
    VIBRATE_LONG,
    auth_response,
    command_frame,
    decode_47_page,
    decode_50_page,
    decode_a9,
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


def test_commands_match_frames_captured_from_the_vendor_app() -> None:
    assert command_frame(CMD_AUTH_CHALLENGE) == bytes.fromhex("010001")
    assert command_frame(CMD_FETCH) == bytes.fromhex("070007")
    assert command_frame(0x95) == bytes.fromhex("950095")
    assert command_frame(0x06, 0x01) == bytes.fromhex("060107")
    assert command_frame(0x06, 0x00) == PROBE_STOP == bytes.fromhex("060006")
    assert (ACK_4C, ACK_47, ACK_50, ACK_4E) == tuple(
        bytes.fromhex(h) for h in ("cc00cc", "c700c7", "d000d0", "ce00ce")
    )
    assert auth_response(bytes.fromhex("F8799925123C"), 0)[-1] == xor_trailer(
        auth_response(bytes.fromhex("F8799925123C"), 0)[:-1]
    )


def test_vibrate_frames_match_the_vendor_app() -> None:
    assert VIBRATE == command_frame(0x0B, 0x03, b"\x01\x64") == bytes.fromhex("0b0301646d")
    assert VIBRATE_LONG == command_frame(0x0B, 0x03, b"\x02\x64") == bytes.fromhex("0b0302646e")


def test_ring_clock_matches_the_time_the_vendor_app_uploaded() -> None:
    # A 0x4c record stamped 0d27014f was uploaded by the app as utc 1798468047.
    assert 0x0D27014F + COUNTER_EPOCH == 1798468047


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
    assert resp[-1] == xor_trailer(resp[:-1])
    v = mac[3] ^ mac[4] ^ mac[5]
    digest = sm3(bytes([v, challenge]))
    assert resp[2:5] == digest[29:32]


def test_sync_open_encodes_channel_and_big_endian_cursor() -> None:
    frame = sync_open_frame(0x0C2298C3, CHANNEL_SLEEP)
    assert frame == bytes.fromhex("02000c2298c30001") + bytes([xor_trailer(bytes.fromhex("02000c2298c30001"))])
    all_day = sync_open_frame(1, CHANNEL_ALL_DAY)
    assert all_day == bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01, CHANNEL_ALL_DAY, 0x01, 0x01])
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


def test_decode_47_page_reads_counter_steps_battery_and_temps() -> None:
    rec = bytearray(47)
    rec[0:4] = (217718993).to_bytes(4, "big")
    rec[4] = 0x02  # subtype
    rec[5] = 88 << 1  # battery 88, active false
    rec[6:8] = (608).to_bytes(2, "big")

    def set_bits(target: bytearray, offset: int, value: int) -> None:
        n = int.from_bytes(bytes(target), "big") | (value << (47 * 8 - offset - 10))
        target[:] = n.to_bytes(47, "big")

    set_bits(rec, 72 + 3 * 20, 690)  # outer[3] -> 34.5 C
    set_bits(rec, 82 + 5 * 20, 685)  # inner[5] -> 34.25 C
    page = bytes([RECORD_47, 0x00, 0x01]) + bytes(rec)
    page += bytes([xor_trailer(page)])
    records = decode_47_page(page)
    assert len(records) == 1
    r = records[0]
    assert r["counter"] == 217718993
    assert r["unix"] == 217718993 + COUNTER_EPOCH
    assert r["steps"] == 608
    assert r["battery"] == 88
    assert r["active"] is False
    assert r["outer_temps"][3] == 34.5
    assert r["inner_temps"][5] == 34.25
    assert len(r["outer_temps"]) == 15 and len(r["inner_temps"]) == 15


def test_decode_47_page_rejects_other_opcodes() -> None:
    try:
        decode_47_page(bytes([RECORD_4C, 0x00, 0x01]))
    except ValueError as err:
        assert "0x47" in str(err)
    else:
        raise AssertionError("expected ValueError")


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


def test_decode_a9_reads_signed_ntc_temperatures() -> None:
    body = bytearray(9)
    body[0] = 0xA9
    body[1:3] = (345).to_bytes(2, "big", signed=True)
    body[3:5] = (-3).to_bytes(2, "big", signed=True)
    frame = bytes(body) + bytes([xor_trailer(bytes(body))])
    temps = decode_a9(frame)
    assert temps["ntc1"] == 34.5
    assert temps["ntc2"] == -0.3


def test_decode_a9_rejects_wrong_opcode_length_or_xor() -> None:
    body = bytearray(9)
    body[0] = 0xA9
    good = bytes(body) + bytes([xor_trailer(bytes(body))])
    for bad in (b"\x87" + good[1:], good[:-1], good[:-1] + bytes([good[-1] ^ 0xFF])):
        try:
            decode_a9(bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad.hex()}")


def test_decode_50_page_reads_hidden_and_entries_without_xor() -> None:
    entry = bytes([0x10, 0x0F]) + (217718993).to_bytes(4, "big")
    page = bytes([0x50, 0x00, 7]) + entry * 2 + b"\x11\x22"  # trailing partial dropped
    decoded = decode_50_page(page)
    assert decoded["hidden"] == 7
    entries = decoded["entries"]
    assert len(entries) == 2
    assert entries[0] == {"type": 0x10, "value": 0x0F, "unix": 217718993 + COUNTER_EPOCH}
    assert entries[1] == entries[0]


def test_decode_50_page_rejects_other_opcodes() -> None:
    try:
        decode_50_page(bytes([RECORD_4C, 0x00]))
    except ValueError as err:
        assert "0x50" in str(err)
    else:
        raise AssertionError("expected ValueError")


def test_charging_in_case_and_not_when_worn() -> None:
    """Frames captured off a Gen 3: it reports work mode 0 while in the case."""
    cased = decode_telemetry(bytes.fromhex("875b0000000000f100f10000000011250b640087"))
    assert cased["in_case"] is True and cased["charging"] is True
    worn = decode_telemetry(bytes.fromhex("875a00000000015201500000000010930bff00a8"))
    assert worn["charging"] is False
