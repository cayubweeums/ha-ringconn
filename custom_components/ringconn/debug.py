"""Gated verbose capture. Nothing is stored or summarized unless debug is on."""

from __future__ import annotations

from typing import Any

CONF_DEBUG = "debug"

KNOWN_OPCODES = frozenset(
    {
        0x01,
        0x02,
        0x06,
        0x07,
        0x10,
        0x11,
        0x15,
        0x47,
        0x4C,
        0x4D,
        0x50,
        0x81,
        0x82,
        0x86,
        0x87,
        0x91,
        0x95,
        0xC7,
        0xCC,
        0xCD,
        0xD0,
    }
)

DEBUG_SENSOR_KEYS = (
    "debug_sync_ok",
    "debug_last_error",
    "debug_frame_count",
    "debug_unknown_opcodes",
    "debug_last_rx",
    "debug_last_tx",
)

_MAX_FRAMES = 4000


def debug_enabled(options: dict[str, Any] | None) -> bool:
    if not options:
        return False
    return bool(options.get(CONF_DEBUG))


def debug_sensor_keys(enabled: bool) -> tuple[str, ...]:
    return DEBUG_SENSOR_KEYS if enabled else ()


class FrameCapture:
    def __init__(self, *, enabled: bool) -> None:
        self.enabled = enabled
        self.frames: list[dict[str, str]] = []
        self.unknown_opcodes: list[str] = []

    def tx(self, frame: bytes) -> None:
        self._add("tx", frame)

    def rx(self, frame: bytes) -> None:
        self._add("rx", frame)
        if frame and frame[0] not in KNOWN_OPCODES:
            self.note_unknown(frame[0])

    def note_unknown(self, opcode: int) -> None:
        if not self.enabled:
            return
        label = f"0x{opcode:02x}"
        if label not in self.unknown_opcodes:
            self.unknown_opcodes.append(label)

    def _add(self, direction: str, frame: bytes) -> None:
        if not self.enabled:
            return
        self.frames.append({"dir": direction, "hex": bytes(frame).hex()})
        if len(self.frames) > _MAX_FRAMES:
            self.frames = self.frames[-_MAX_FRAMES:]

    def summary(self) -> dict[str, Any]:
        if not self.enabled:
            return {}
        last_rx = next((row["hex"] for row in reversed(self.frames) if row["dir"] == "rx"), "")
        last_tx = next((row["hex"] for row in reversed(self.frames) if row["dir"] == "tx"), "")
        return {
            "debug_frame_count": len(self.frames),
            "debug_unknown_opcodes": ",".join(self.unknown_opcodes),
            "debug_last_rx": last_rx,
            "debug_last_tx": last_tx,
        }
