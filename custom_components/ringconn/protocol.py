"""RingConn BLE protocol helpers.

Independent Python implementation of published wire observations.
Does not include OpenCircuit or RingLink source.
"""

from __future__ import annotations

from collections.abc import Callable

SERVICE = "8327ad99-2d87-4a22-a8ce-6dd7971c0437"
WRITE_UUID = "8327ad98-2d87-4a22-a8ce-6dd7971c0437"
NOTIFY_UUID = "8327ad97-2d87-4a22-a8ce-6dd7971c0437"

CMD_AUTH_CHALLENGE = 0x01
CMD_SYNC_OPEN = 0x02
CMD_LIVE_MODE = 0x06
CMD_FETCH = 0x07
CMD_SENSOR_TEMP = 0x29
CMD_LIVE_POLL = 0x95
CMD_HEARTBEAT_ACK = 0x91
REPLY_SENSOR_TEMP = 0xA9

LIVE_MODE_HR = 0x01
LIVE_MODE_SPO2 = 0x02

CHANNEL_SLEEP = 0x00
CHANNEL_SPORT = 0x02
CHANNEL_ALL_DAY = 0x03

RECORD_4C = 0x4C
RECORD_47 = 0x47
RECORD_4D = 0x4D
RECORD_50 = 0x50
RECORD_10 = 0x10
RECORD_15 = 0x15
RECORD_86 = 0x86
RECORD_87 = 0x87
RECORD_11 = 0x11
RECORD_4E = 0x4E


def xor_trailer(body: bytes) -> int:
    value = 0
    for byte in body:
        value ^= byte
    return value


def with_trailer(body: bytes) -> bytes:
    """Every frame, in both directions, ends in the XOR of the bytes before it."""
    return body + bytes([xor_trailer(body)])


ACK_4C = with_trailer(bytes([0xCC, 0x00]))
ACK_47 = with_trailer(bytes([0xC7, 0x00]))
ACK_4D = with_trailer(bytes([0xCD, 0x00]))
ACK_50 = with_trailer(bytes([0xD0, 0x00]))
ACK_11 = with_trailer(bytes([0x91, 0x00]))

VIBRATE = with_trailer(bytes([0x0B, 0x03, 0x01, 0x64]))
VIBRATE_LONG = with_trailer(bytes([0x0B, 0x03, 0x02, 0x64]))
LED_ON = with_trailer(bytes([0x24, 0x01]))
LED_OFF = with_trailer(bytes([0x24, 0x00]))

# Debug probe frames. Every probe always sends STOP in a finally block so the
# ring never streams until it times out on its own.
PROBE_STOP = with_trailer(bytes([0x06, 0x00]))
PPG_PROBE_START = with_trailer(bytes([CMD_SENSOR_TEMP, 0x00]))
PPG_PROBE_STREAM = with_trailer(bytes([0x06, 0x05]))
ACCEL_PROBE_START = with_trailer(bytes([0x23, 0x03]))
WORKOUT_PROBE_START = with_trailer(bytes([0x06, 0x03, 0x07, 0x04]))
ACK_4E = with_trailer(bytes([0xCE, 0x00]))

EPOCH_LEN = 23
# Ring clock zero: 2020-01-01 00:00 at UTC+8, whatever the wearer's time zone.
COUNTER_EPOCH = 1577808000
CURSOR_EPOCH = COUNTER_EPOCH  # one ring clock for cursor and records
SM3_ABC = "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0"

_SM3_IV = (
    0x7380166F,
    0x4914B2B9,
    0x172442D7,
    0xDA8A0600,
    0xA96F30BC,
    0x163138AA,
    0xE38DEE4D,
    0xB0FB0E4E,
)


def _rotl(value: int, bits: int) -> int:
    bits %= 32
    return ((value << bits) | (value >> (32 - bits))) & 0xFFFFFFFF


def _p0(value: int) -> int:
    return value ^ _rotl(value, 9) ^ _rotl(value, 17)


def _p1(value: int) -> int:
    return value ^ _rotl(value, 15) ^ _rotl(value, 23)


def _ff(x: int, y: int, z: int, j: int) -> int:
    if j < 16:
        return x ^ y ^ z
    return (x & y) | (x & z) | (y & z)


def _gg(x: int, y: int, z: int, j: int) -> int:
    if j < 16:
        return x ^ y ^ z
    return (x & y) | ((~x) & z)


def sm3(data: bytes) -> bytes:
    """Return the SM3 digest of data (GB/T 32905)."""
    bit_len = len(data) * 8
    padded = data + b"\x80"
    while (len(padded) % 64) != 56:
        padded += b"\x00"
    padded += bit_len.to_bytes(8, "big")

    state = list(_SM3_IV)
    for offset in range(0, len(padded), 64):
        block = padded[offset : offset + 64]
        w = [int.from_bytes(block[i : i + 4], "big") for i in range(0, 64, 4)]
        for j in range(16, 68):
            w.append(
                _p1(w[j - 16] ^ w[j - 9] ^ _rotl(w[j - 3], 15))
                ^ _rotl(w[j - 13], 7)
                ^ w[j - 6]
            )
        w1 = [w[j] ^ w[j + 4] for j in range(64)]
        a, b, c, d, e, f, g, h = state
        for j in range(64):
            t = 0x79CC4519 if j < 16 else 0x7A879D8A
            ss1 = _rotl((_rotl(a, 12) + e + _rotl(t, j)) & 0xFFFFFFFF, 7)
            ss2 = ss1 ^ _rotl(a, 12)
            tt1 = (_ff(a, b, c, j) + d + ss2 + w1[j]) & 0xFFFFFFFF
            tt2 = (_gg(e, f, g, j) + h + ss1 + w[j]) & 0xFFFFFFFF
            d = c
            c = _rotl(b, 9)
            b = a
            a = tt1
            h = g
            g = _rotl(f, 19)
            f = e
            e = _p0(tt2)
        state = [
            (state[0] ^ a) & 0xFFFFFFFF,
            (state[1] ^ b) & 0xFFFFFFFF,
            (state[2] ^ c) & 0xFFFFFFFF,
            (state[3] ^ d) & 0xFFFFFFFF,
            (state[4] ^ e) & 0xFFFFFFFF,
            (state[5] ^ f) & 0xFFFFFFFF,
            (state[6] ^ g) & 0xFFFFFFFF,
            (state[7] ^ h) & 0xFFFFFFFF,
        ]
    return b"".join(word.to_bytes(4, "big") for word in state)


def command_frame(cmd: int, sub: int = 0x00, payload: bytes = b"") -> bytes:
    """Build a host command. The auth command carries no sub byte with a payload."""
    head = bytes([cmd]) if payload and cmd == CMD_AUTH_CHALLENGE else bytes([cmd, sub])
    return with_trailer(head + payload)


def response_ok(frame: bytes, *, allow_no_xor: bool = False) -> bool:
    if len(frame) < 2:
        return False
    if allow_no_xor and frame[0] == RECORD_50:
        return True
    return xor_trailer(frame[:-1]) == frame[-1]


def auth_response(mac: bytes, challenge: int) -> bytes:
    if len(mac) != 6:
        raise ValueError("MAC must be 6 bytes")
    key = mac[3] ^ mac[4] ^ mac[5]
    digest = sm3(bytes([key, challenge & 0xFF]))
    return with_trailer(bytes([0x01, 0x01, digest[29], digest[30], digest[31]]))


def sync_open_frame(cursor: int, channel: int) -> bytes:
    return command_frame(
        CMD_SYNC_OPEN,
        payload=cursor.to_bytes(4, "big") + bytes([channel, 0x01]),
    )


def decode_epoch(record: bytes) -> dict[str, int | float | None]:
    if len(record) < EPOCH_LEN:
        raise ValueError("epoch record too short")
    hr = record[4]
    hrv = record[5]
    spo2 = record[8]
    rr_raw = record[7]
    return {
        "counter": int.from_bytes(record[0:4], "big"),
        "heart_rate": None if hr < 30 else hr,
        "hrv_rmssd": None if hrv == 0 else hrv,
        "confidence": record[6],
        "respiratory_rate": None if rr_raw == 0 else rr_raw / 8.0,
        "spo2": None if spo2 < 50 or spo2 > 100 else spo2,
        # Five 30 s motion counts resting at 1 each, so 5 means perfectly still
        # (ringlink Records.kt).
        "motion": sum(record[10:15]),
        "motion_slots": list(record[10:15]),
    }


def decode_live_sample(frame: bytes) -> dict[str, int | None]:
    if not frame or frame[0] != RECORD_15:
        raise ValueError("not a live 0x15 sample")
    if not response_ok(frame):
        raise ValueError("live sample xor mismatch")
    body = frame[:-1]
    sample: dict[str, int | None] = {"heart_rate": None, "spo2": None}
    if len(body) >= 3 and body[1] == 0x00:
        heart_rate = body[2]
        sample["heart_rate"] = None if heart_rate < 30 else heart_rate
    if len(body) >= 15 and body[1] == 0x01:
        spo2 = body[14]
        sample["spo2"] = None if spo2 < 50 or spo2 > 100 else spo2
    return sample


def decode_4c_page(page: bytes) -> list[dict[str, int | float | None]]:
    if not page or page[0] != RECORD_4C:
        raise ValueError("not a 0x4c page")
    body = page[3:-1] if response_ok(page) else page[3:]
    epochs = []
    for offset in range(0, len(body) - (len(body) % EPOCH_LEN), EPOCH_LEN):
        epochs.append(decode_epoch(body[offset : offset + EPOCH_LEN]))
    return epochs


RECORD_47_LEN = 47


def decode_47_page(page: bytes) -> list[dict[str, int | float | bool | list[float]]]:
    if not page or page[0] != RECORD_47:
        raise ValueError("not a 0x47 page")
    body = page[3:-1] if response_ok(page) else page[3:]
    records = []
    for offset in range(0, len(body) - (len(body) % RECORD_47_LEN), RECORD_47_LEN):
        r = body[offset : offset + RECORD_47_LEN]
        bits = int.from_bytes(r, "big")

        def _temp(bit_offset: int) -> float:
            return ((bits >> (RECORD_47_LEN * 8 - bit_offset - 10)) & 0x3FF) / 20.0

        counter = int.from_bytes(r[0:4], "big")
        records.append(
            {
                "counter": counter,
                "unix": counter + COUNTER_EPOCH,
                "subtype": r[4],
                "battery": r[5] >> 1,
                "active": bool(r[5] & 1),
                "steps": int.from_bytes(r[6:8], "big"),
                "active_time": r[8],
                "outer_temps": [_temp(72 + i * 20) for i in range(15)],
                "inner_temps": [_temp(82 + i * 20) for i in range(15)],
            }
        )
    return records


def decode_telemetry(frame: bytes) -> dict[str, int | float | bool | None]:
    if not frame or frame[0] not in (RECORD_10, RECORD_87):
        raise ValueError("not a telemetry descriptor")
    if not response_ok(frame):
        raise ValueError("telemetry xor mismatch")
    body = frame[:-1]
    if len(body) < 18:
        raise ValueError("telemetry too short")
    case = body[17]
    in_case = case != 0xFF
    # A Gen 3 sitting in its case reports mode 0, not 4, while its voltage and
    # battery climb, so a powered case and a battery below full also count.
    in_powered_case = in_case and case & 0x7F > 0 and body[1] < 100
    return {
        "battery": body[1],
        "charging": body[2] == 0x04 or in_powered_case,
        # Raw work mode byte; older rings report 4 on the charger.
        "work_mode": body[2],
        "steps": int.from_bytes(body[4:6], "big"),
        "skin_temperature": int.from_bytes(body[6:8], "big", signed=True) / 10.0,
        "skin_temperature_2": int.from_bytes(body[8:10], "big", signed=True) / 10.0,
        "battery_mv": int.from_bytes(body[14:16], "big"),
        "in_case": in_case,
        "case_battery": None if case == 0xFF else case & 0x7F,
        "case_charging": False if case == 0xFF else bool(case & 0x80),
    }


def decode_a9(frame: bytes) -> dict[str, float]:
    """Decode a 0xA9 sensor temperature reply (ntc1/ntc2 in 0.1 C)."""
    if not frame or frame[0] != REPLY_SENSOR_TEMP:
        raise ValueError("not an 0xa9 reply")
    if len(frame) != 10:
        raise ValueError("0xa9 reply must be 10 bytes")
    if not response_ok(frame):
        raise ValueError("0xa9 xor mismatch")
    return {
        "ntc1": int.from_bytes(frame[1:3], "big", signed=True) / 10.0,
        "ntc2": int.from_bytes(frame[3:5], "big", signed=True) / 10.0,
    }


def decode_50_page(page: bytes) -> dict[str, object]:
    """Decode a 0x50 event-log page: no trailing XOR, whole 6-byte entries only."""
    if not page or page[0] != RECORD_50:
        raise ValueError("not a 0x50 page")
    if len(page) < 3:
        raise ValueError("0x50 page too short")
    hidden = page[2]
    body = page[3:]
    entries: list[dict[str, int]] = []
    for offset in range(0, len(body) - (len(body) % 6), 6):
        entry = body[offset : offset + 6]
        counter = int.from_bytes(entry[2:6], "big")
        entries.append({"type": entry[0], "value": entry[1], "unix": counter + COUNTER_EPOCH})
    return {"hidden": hidden, "entries": entries}


def persist_then_ack(page: bytes, persist: Callable[[bytes], None]) -> bytes:
    persist(page)
    opcode = page[0] if page else 0
    acks = {
        RECORD_4C: ACK_4C,
        RECORD_47: ACK_47,
        RECORD_4D: ACK_4D,
        RECORD_50: ACK_50,
        RECORD_11: ACK_11,
    }
    if opcode not in acks:
        raise ValueError(f"no ack for opcode {opcode:#x}")
    return acks[opcode]


def is_ringconn_name(name: str | None) -> bool:
    return bool(name) and name.upper().startswith("RINGCONN")


def generation_from_firmware(firmware: str | None) -> str:
    if not firmware:
        return "unknown"
    text = firmware.upper()
    if text.startswith("FR05"):
        return "gen3"
    if text.startswith("FR04"):
        return "gen2_air"
    if text.startswith("FR02"):
        return "gen2"
    return "unknown"


def parse_mac(address: str) -> bytes:
    parts = address.replace("-", ":").split(":")
    if len(parts) != 6:
        raise ValueError("invalid MAC")
    return bytes(int(part, 16) for part in parts)
