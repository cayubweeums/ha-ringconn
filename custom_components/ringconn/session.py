"""Read-only RingConn GATT session. History ACKs happen only after persist."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .debug import FrameCapture
from .eventlog import EventLog
from .pairing import pair_ble_client
from .protocol import (
    ACCEL_PROBE_START,
    ACK_4E,
    CHANNEL_ALL_DAY,
    CHANNEL_SLEEP,
    CHANNEL_SPORT,
    CMD_AUTH_CHALLENGE,
    CMD_FETCH,
    CMD_LIVE_MODE,
    CMD_LIVE_POLL,
    CMD_SENSOR_TEMP,
    COUNTER_EPOCH,
    CURSOR_EPOCH,
    LIVE_MODE_HR,
    LIVE_MODE_SPO2,
    NOTIFY_UUID,
    PPG_PROBE_START,
    PPG_PROBE_STREAM,
    PROBE_STOP,
    RECORD_10,
    RECORD_11,
    RECORD_15,
    RECORD_47,
    RECORD_4C,
    RECORD_4D,
    RECORD_4E,
    RECORD_50,
    RECORD_86,
    RECORD_87,
    REPLY_SENSOR_TEMP,
    LED_OFF,
    LED_ON,
    VIBRATE,
    VIBRATE_LONG,
    WORKOUT_PROBE_START,
    WRITE_UUID,
    auth_response,
    command_frame,
    decode_4c_page,
    decode_a9,
    decode_live_sample,
    decode_telemetry,
    parse_mac,
    persist_then_ack,
    response_ok,
    sync_open_frame,
)

_LOGGER = logging.getLogger(__name__)
_NOTIFY_WAIT = 8.0
_MAX_REFETCH = 3
# Unanswered live polls before giving up on a mode.
_MAX_SILENT_POLLS = 2
# Button command -> probe kind used by _run_probe.
_PROBE_COMMANDS = {
    "probe_ppg": "ppg",
    "probe_accel": "accel",
    "probe_workout": "workout",
}
_HISTORY_PAGES = (RECORD_4C, RECORD_47, RECORD_4D, RECORD_50, RECORD_11)
# Standard Device Information Service characteristics (assigned numbers).
_DEVICE_INFO = {
    "firmware": "00002a26",
    "model_number": "00002a24",
    "serial_number": "00002a25",
    "hardware_revision": "00002a27",
    "manufacturer": "00002a29",
}


class RingConnSession:
    def __init__(
        self,
        client: Any,
        *,
        address: str,
        persist_page: Callable[[bytes], None],
        flush_pages: Callable[[], Awaitable[None]] | None = None,
        capture: FrameCapture | None = None,
        log: EventLog | None = None,
        live_settle_s: float = 10.0,
        live_poll_s: float = 2.0,
        live_polls: int = 6,
        find_hold_s: float = 10.0,
        probe_settle_s: float = 2.5,
        probe_collect_s: float = 30.0,
        probe_workout_collect_s: float = 60.0,
        leave_history: bool = False,
    ) -> None:
        self._leave_history = leave_history
        self._client = client
        self._address = address
        self._persist_page = persist_page
        self._flush_pages = flush_pages
        self.capture = capture or FrameCapture(enabled=False)
        self._write_lock = asyncio.Lock()
        self._log = log or EventLog(".", "", enabled=False)
        self._open = False
        self._live_settle_s = live_settle_s
        self._live_poll_s = live_poll_s
        self._live_polls = live_polls
        self._find_hold_s = find_hold_s
        self._probe_settle_s = probe_settle_s
        self._probe_collect_s = probe_collect_s
        self._probe_workout_collect_s = probe_workout_collect_s
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._epochs: list[dict[str, Any]] = []

    def _on_notify(self, _handle: int, data: bytearray) -> None:
        frame = bytes(data)
        self.capture.rx(frame)
        self._log.emit("frame", dir="rx", hex=frame.hex())
        if self.capture.enabled:
            _LOGGER.info("RX %s", frame.hex())
        self._queue.put_nowait(frame)

    async def _write(self, frame: bytes) -> None:
        # A button press may write while a sync is running on the same link.
        async with self._write_lock:
            self.capture.tx(frame)
            self._log.emit("frame", dir="tx", hex=frame.hex())
            if self.capture.enabled:
                _LOGGER.info("TX %s", frame.hex())
            await self._client.write_gatt_char(WRITE_UUID, frame, response=True)

    async def _read(self, timeout: float = _NOTIFY_WAIT) -> bytes | None:
        try:
            frame = await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except TimeoutError:
            return None
        # The ring streams history whenever it likes (a plain fetch also walks
        # its resume pointer), so keep pages here no matter who is reading.
        if frame and frame[0] in _HISTORY_PAGES:
            if frame[0] == RECORD_4C:
                self._epochs.extend(decode_4c_page(frame))
            await self._persist_and_ack(frame)
        return frame

    async def open(self) -> None:
        """Bond, subscribe and authenticate. Once per connection."""
        if self._open:
            return
        started = time.monotonic()
        paired = await pair_ble_client(self._client)
        self._log.emit("pair", ok=paired, seconds=round(time.monotonic() - started, 2))
        if not paired:
            raise RuntimeError("RingConn LE bond failed")
        if self.capture.enabled:
            _LOGGER.info("pair attempted ok=%s", paired)
        await self._client.start_notify(NOTIFY_UUID, self._on_notify)

        self._info = await self._read_device_info()
        await self._write(command_frame(CMD_AUTH_CHALLENGE))
        challenge_frame = await self._expect(0x81)
        if challenge_frame is None or len(challenge_frame) < 4:
            raise RuntimeError("RingConn auth challenge missing")
        challenge = challenge_frame[2]
        await self._write(auth_response(parse_mac(self._address), challenge))
        auth_table = await self._expect(0x81)
        if auth_table is None:
            raise RuntimeError("RingConn auth response missing")
        self._open = True
        self._log.emit(
            "session_open",
            seconds=round(time.monotonic() - started, 2),
            # The serial number stays out of files that may get shared.
            info={k: v for k, v in self._info.items() if k != "serial_number"},
        )

    async def send(self, command: str) -> None:
        """Vibrate or find. Needs an open session; safe during a sync."""
        if command == "find":
            try:
                await self._write(LED_ON)
                await asyncio.sleep(self._find_hold_s)
            finally:
                await self._write(LED_OFF)
        else:
            await self._write({"vibrate": VIBRATE, "vibrate_long": VIBRATE_LONG}[command])

    async def keepalive(self) -> dict[str, Any] | None:
        """Keep an idle link warm without moving the ring's history pointer.

        Returns the telemetry if the ring answered with any.
        """
        # A temperature read only reads. Do not use 0xD0 here: it acknowledges
        # the ring's event log.
        await self._write(command_frame(CMD_SENSOR_TEMP))
        telemetry = None
        while (frame := await self._read(timeout=1.0)) is not None:
            if frame and frame[0] in (RECORD_10, RECORD_87) and response_ok(frame):
                with contextlib.suppress(ValueError):
                    telemetry = decode_telemetry(frame)
        return telemetry

    async def run(self, *, measure: bool = False, command: str | None = None) -> dict[str, Any]:
        await self.open()
        # Frames that arrived while idle; history among them still gets saved.
        while not self._queue.empty():
            await self._read(timeout=0.1)
        if command in _PROBE_COMMANDS:
            await self._run_probe(_PROBE_COMMANDS[command])
        elif command:
            await self.send(command)

        live = {"heart_rate": None, "spo2": None}
        # Measuring starts with a fetch, which moves the history pointer.
        if measure and not self._leave_history:
            await self._write(command_frame(CMD_FETCH))
            before = await self._collect_telemetry()
            # Nothing to measure from inside the case.
            if before is None or not before.get("in_case"):
                live = await self._live_suite()

        if self._leave_history:
            # Only telemetry the ring pushes by itself is available without a
            # fetch. Getting none is not a failed sync.
            telemetry = await self.keepalive() or {}
        else:
            await self._write(command_frame(CMD_FETCH))
            telemetry = await self._collect_telemetry()
            if telemetry is None:
                raise RuntimeError("RingConn sent no telemetry")
        ntc1: float | None = None
        ntc2: float | None = None
        await self._write(command_frame(CMD_SENSOR_TEMP))
        temp_frame = await self._expect(REPLY_SENSOR_TEMP)
        if temp_frame is not None:
            try:
                temps = decode_a9(temp_frame)
                ntc1 = temps["ntc1"]
                ntc2 = temps["ntc2"]
            except ValueError:
                pass
        if not self._leave_history:
            await self._drain_history()
        # Start a fresh list for the next sync on this connection.
        epochs, self._epochs = self._epochs, []
        last = _last_valid(epochs)
        result = {
            **self._info,
            "battery": telemetry.get("battery"),
            "steps": telemetry.get("steps"),
            "skin_temperature": telemetry.get("skin_temperature"),
            "charging": telemetry.get("charging"),
            "in_case": telemetry.get("in_case"),
            "battery_mv": telemetry.get("battery_mv"),
            "case_battery": telemetry.get("case_battery"),
            # Unknown, not "off", while the ring is out of the case.
            "case_charging": telemetry.get("case_charging")
            if telemetry.get("in_case")
            else None,
            "skin_temperature_2": telemetry.get("skin_temperature_2"),
            "ntc1_temperature": ntc1,
            "ntc2_temperature": ntc2,
            "heart_rate": live.get("heart_rate")
            if live.get("heart_rate") is not None
            else (None if last is None else last.get("heart_rate")),
            "hrv_rmssd": None if last is None else last.get("hrv_rmssd"),
            "spo2": live.get("spo2")
            if live.get("spo2") is not None
            else (None if last is None else last.get("spo2")),
            "respiratory_rate": None if last is None else last.get("respiratory_rate"),
            "history_confidence": None if last is None else last.get("confidence"),
            "history_counter": None if last is None else last.get("counter"),
            "history_epochs": len(epochs),
            "paired": True,
            # Drained epochs ride out on the result so the coordinator can keep
            # a bounded vitals buffer for sleep-session state; it pops this key.
        }
        result.update(self.capture.summary())
        return result

    async def _read_device_info(self) -> dict[str, str | None]:
        info: dict[str, str | None] = {}
        for key, short in _DEVICE_INFO.items():
            try:
                raw = await self._client.read_gatt_char(
                    f"{short}-0000-1000-8000-00805f9b34fb"
                )
                text = bytes(raw).decode("ascii").strip("\x00") or None
            except Exception:  # noqa: BLE001 - optional characteristic
                text = None
            info[key] = text
            if text and self.capture.enabled and key != "serial_number":
                _LOGGER.info("%s %s", key, text)
        return info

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
        return None

    async def _run_probe(self, kind: str) -> None:
        """Collect every notification for the probe duration.

        The stop frame always goes out, even when collection raises, so the
        ring never streams until it times out on its own.
        """
        start = {
            "ppg": [PPG_PROBE_START],
            "accel": [ACCEL_PROBE_START],
            "workout": [WORKOUT_PROBE_START],
        }[kind]
        collect_s = (
            self._probe_workout_collect_s if kind == "workout" else self._probe_collect_s
        )
        try:
            for frame in start:
                await self._write(frame)
            if kind == "ppg":
                if self._probe_settle_s > 0:
                    await asyncio.sleep(self._probe_settle_s)
                await self._write(PPG_PROBE_STREAM)
            deadline = asyncio.get_event_loop().time() + collect_s
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    break
                frame = await self._read(timeout=min(remaining, _NOTIFY_WAIT))
                if frame is None:
                    continue
                if kind == "workout" and frame[0] == RECORD_4E:
                    await self._write(ACK_4E)
        finally:
            await self._write(PROBE_STOP)

    async def _live_suite(self) -> dict[str, int | None]:
        live: dict[str, int | None] = {"heart_rate": None, "spo2": None}
        for mode, key in ((LIVE_MODE_HR, "heart_rate"), (LIVE_MODE_SPO2, "spo2")):
            await self._write(command_frame(CMD_LIVE_MODE, sub=mode))
            await self._expect(RECORD_86)
            if self._live_settle_s:
                await asyncio.sleep(self._live_settle_s)
            silent = 0
            for _ in range(self._live_polls):
                if self._live_poll_s:
                    await asyncio.sleep(self._live_poll_s)
                await self._write(command_frame(CMD_LIVE_POLL))
                frame = await self._expect(RECORD_15)
                if frame is None:
                    silent += 1
                    if silent >= _MAX_SILENT_POLLS:
                        break
                    continue
                silent = 0
                try:
                    sample = decode_live_sample(frame)
                except ValueError:
                    continue
                value = sample.get(key)
                if value is not None:
                    live[key] = value
                    break
        # Leave the optical sensor off, not running until the ring times out.
        await self._write(command_frame(CMD_LIVE_MODE, sub=0x00))
        return live

    async def _persist_and_ack(self, frame: bytes) -> None:
        """The ACK erases the page from the ring, so it must be on disk first."""
        ack = persist_then_ack(frame, self._persist_page)
        if self._flush_pages is not None:
            await self._flush_pages()
        # A page the ring pushes by itself is still saved, just not ACKed.
        if not self._leave_history:
            await self._write(ack)

    async def _drain_history(self) -> None:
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
            refetches = 0
            while quiet < 3:
                frame = await self._read(timeout=4.0)
                if frame is None:
                    quiet += 1
                    continue
                quiet = 0
                if frame[0] == RECORD_50:
                    break
                if frame[0] in (RECORD_10, RECORD_87) and response_ok(frame):
                    # A ring with nothing left answers every fetch with telemetry.
                    refetches += 1
                    if refetches > _MAX_REFETCH:
                        break
                    await self._write(command_frame(CMD_FETCH))


def _last_valid(epochs: list[dict[str, Any]]) -> dict[str, Any] | None:
    for epoch in reversed(epochs):
        if epoch.get("heart_rate") is not None:
            return epoch
    return epochs[-1] if epochs else None


def epoch_unix(counter: int) -> int:
    return counter + COUNTER_EPOCH
