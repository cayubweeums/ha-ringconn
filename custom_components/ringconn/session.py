"""Read-only RingConn GATT session. History ACKs happen only after persist."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from .debug import FrameCapture
from .pairing import pair_ble_client
from .protocol import (
    ACK_11,
    CHANNEL_ALL_DAY,
    CHANNEL_SLEEP,
    CHANNEL_SPORT,
    CMD_AUTH_CHALLENGE,
    CMD_FETCH,
    COUNTER_EPOCH,
    CURSOR_EPOCH,
    NOTIFY_UUID,
    RECORD_10,
    RECORD_11,
    RECORD_47,
    RECORD_4C,
    RECORD_4D,
    RECORD_50,
    RECORD_87,
    WRITE_UUID,
    auth_response,
    command_frame,
    decode_4c_page,
    decode_telemetry,
    parse_mac,
    persist_then_ack,
    response_ok,
    sync_open_frame,
)

_LOGGER = logging.getLogger(__name__)
_NOTIFY_WAIT = 8.0


class RingConnSession:
    def __init__(
        self,
        client: Any,
        *,
        address: str,
        persist_page: Callable[[bytes], None],
        capture: FrameCapture | None = None,
    ) -> None:
        self._client = client
        self._address = address
        self._persist_page = persist_page
        self._capture = capture or FrameCapture(enabled=False)
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    def _on_notify(self, _handle: int, data: bytearray) -> None:
        frame = bytes(data)
        self._capture.rx(frame)
        if self._capture.enabled:
            _LOGGER.info("RX %s", frame.hex())
        self._queue.put_nowait(frame)

    async def _write(self, frame: bytes) -> None:
        self._capture.tx(frame)
        if self._capture.enabled:
            _LOGGER.info("TX %s", frame.hex())
        await self._client.write_gatt_char(WRITE_UUID, frame, response=True)

    async def _read(self, timeout: float = _NOTIFY_WAIT) -> bytes | None:
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except TimeoutError:
            return None

    async def run(self) -> dict[str, Any]:
        paired = await pair_ble_client(self._client)
        if not paired:
            raise RuntimeError("RingConn LE bond failed")
        if self._capture.enabled:
            _LOGGER.info("pair attempted ok=%s", paired)
        await self._client.start_notify(NOTIFY_UUID, self._on_notify)

        firmware = await self._read_firmware()
        await self._write(command_frame(CMD_AUTH_CHALLENGE))
        challenge_frame = await self._expect(0x81)
        if challenge_frame is None or len(challenge_frame) < 4:
            raise RuntimeError("RingConn auth challenge missing")
        challenge = challenge_frame[2]
        await self._write(auth_response(parse_mac(self._address), challenge))
        auth_table = await self._expect(0x81)
        if auth_table is None:
            raise RuntimeError("RingConn auth response missing")

        await self._write(command_frame(CMD_FETCH))
        telemetry = await self._collect_telemetry()
        epochs = await self._drain_history()
        last = _last_valid(epochs)
        result = {
            "firmware": firmware,
            "battery": None if telemetry is None else telemetry.get("battery"),
            "steps": None if telemetry is None else telemetry.get("steps"),
            "skin_temperature": None
            if telemetry is None
            else telemetry.get("skin_temperature"),
            "charging": None if telemetry is None else telemetry.get("charging"),
            "in_case": None if telemetry is None else telemetry.get("in_case"),
            "battery_mv": None if telemetry is None else telemetry.get("battery_mv"),
            "skin_temperature_2": None
            if telemetry is None
            else telemetry.get("skin_temperature_2"),
            "heart_rate": None if last is None else last.get("heart_rate"),
            "hrv_rmssd": None if last is None else last.get("hrv_rmssd"),
            "spo2": None if last is None else last.get("spo2"),
            "respiratory_rate": None if last is None else last.get("respiratory_rate"),
            "history_epochs": len(epochs),
            "paired": paired,
        }
        result.update(self._capture.summary())
        return result

    async def _read_firmware(self) -> str | None:
        try:
            raw = await self._client.read_gatt_char("00002a26-0000-1000-8000-00805f9b34fb")
        except Exception:  # noqa: BLE001
            return None
        try:
            text = bytes(raw).decode("ascii").strip("\x00")
        except UnicodeDecodeError:
            return None
        if self._capture.enabled:
            _LOGGER.info("firmware %s", text)
        return text

    async def _expect(self, opcode: int) -> bytes | None:
        deadline = asyncio.get_event_loop().time() + _NOTIFY_WAIT
        while asyncio.get_event_loop().time() < deadline:
            frame = await self._read(timeout=max(0.1, deadline - asyncio.get_event_loop().time()))
            if frame is None:
                return None
            if frame and frame[0] == opcode and (opcode == RECORD_50 or response_ok(frame)):
                return frame
        return None

    async def _collect_telemetry(self) -> dict[str, Any] | None:
        deadline = asyncio.get_event_loop().time() + _NOTIFY_WAIT
        while asyncio.get_event_loop().time() < deadline:
            frame = await self._read(timeout=max(0.1, deadline - asyncio.get_event_loop().time()))
            if frame is None:
                return None
            if frame[0] in (RECORD_10, RECORD_87) and response_ok(frame):
                return decode_telemetry(frame)
            if frame[0] == RECORD_11:
                await self._write(ACK_11)
        return None

    async def _drain_history(self) -> list[dict[str, Any]]:
        epochs: list[dict[str, Any]] = []
        now_cursor = int(__import__("time").time()) - CURSOR_EPOCH
        for channel in (CHANNEL_SLEEP, CHANNEL_ALL_DAY, CHANNEL_SPORT):
            await self._write(sync_open_frame(now_cursor, channel))
            opened = await self._expect(0x82)
            if opened is None:
                continue
            if len(opened) > 2 and opened[1] == 0xFF:
                continue
            await self._write(command_frame(CMD_FETCH))
            quiet = 0
            while quiet < 3:
                frame = await self._read(timeout=4.0)
                if frame is None:
                    quiet += 1
                    continue
                quiet = 0
                if frame[0] == RECORD_4C:
                    ack = persist_then_ack(frame, self._persist_page)
                    epochs.extend(decode_4c_page(frame))
                    await self._write(ack)
                elif frame[0] in (RECORD_47, RECORD_4D, RECORD_50, RECORD_11):
                    ack = persist_then_ack(frame, self._persist_page)
                    await self._write(ack)
                    if frame[0] == RECORD_50:
                        break
                elif frame[0] in (RECORD_10, RECORD_87) and response_ok(frame):
                    await self._write(command_frame(CMD_FETCH))
        return epochs


def _last_valid(epochs: list[dict[str, Any]]) -> dict[str, Any] | None:
    for epoch in reversed(epochs):
        if epoch.get("heart_rate") is not None:
            return epoch
    return epochs[-1] if epochs else None


def epoch_unix(counter: int) -> int:
    return counter + COUNTER_EPOCH
