"""Gated verbose capture. Nothing is stored or summarized unless debug is on."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timedelta, timezone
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
        0x12,
        0x13,
        0x15,
        0x4E,
        0x47,
        0x4C,
        0x4D,
        0x50,
        0x81,
        0x82,
        0x85,
        0x86,
        0x87,
        0x8B,
        0x91,
        0x95,
        0xA3,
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

# Rolling debug-log caps. Applied oldest-first, pure and HA-free so tests can
# exercise them directly.
MAX_HEX_CHARS = 8_000_000
RETENTION_DAYS = 14


def debug_enabled(options: dict[str, Any] | None) -> bool:
    if not options:
        return False
    return bool(options.get(CONF_DEBUG))


def debug_sensor_keys(enabled: bool) -> tuple[str, ...]:
    return DEBUG_SENSOR_KEYS if enabled else ()


def _entry_age_seconds(entry: dict[str, Any], now: datetime) -> float | None:
    """Age of an entry by its ISO UTC 'time' field; None when unreadable."""
    raw = entry.get("time")
    try:
        stamp = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (now - stamp).total_seconds()


def trim_debug_entries(
    entries: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    max_hex_chars: int = MAX_HEX_CHARS,
    retention_days: float = RETENTION_DAYS,
) -> list[dict[str, Any]]:
    """Drop entries older than the retention window and enough oldest ones to

    keep the total frame-hex characters within the cap. Pure: no HA imports.
    """
    if not entries:
        return []
    now = now or datetime.now(timezone.utc)
    kept: list[dict[str, Any]] = []
    for entry in entries:  # oldest first; drop stale ones outright
        age = _entry_age_seconds(entry, now)
        if age is None or age <= retention_days * 86400:
            kept.append(entry)
    # Drop the oldest until the frame-hex total fits the cap.
    total = sum(len(row["hex"]) for e in kept for row in (e.get("frames") or []))
    start = 0
    while total > max_hex_chars and start < len(kept):
        total -= sum(len(row["hex"]) for row in (kept[start].get("frames") or []))
        start += 1
    return kept[start:]


class DebugLog:
    """In-memory rolling window of debug entries, persisted through a callback."""

    def __init__(self, *, enabled: bool) -> None:
        self.enabled = enabled
        self._entries: deque[dict[str, Any]] = deque()

    @property
    def entries(self) -> list[dict[str, Any]]:
        return list(self._entries)

    async def restore(self, entries: list[dict[str, Any]]) -> None:
        """Load persisted entries back into the rolling window."""
        if not self.enabled:
            return
        self._entries = deque(trim_debug_entries([*entries, *self._entries]))

    async def append(self, entry: dict[str, Any], *, persist=None) -> None:
        """Append one entry when debug is on; trim and persist. Off = nothing."""
        if not self.enabled:
            return
        self._entries = deque(trim_debug_entries([*self._entries, entry]))
        if persist is not None:
            await persist(self.entries)


class FrameCapture:
    def __init__(self, *, enabled: bool) -> None:
        self.enabled = enabled
        self.frames: list[dict[str, str]] = []
        self.unknown_opcodes: list[str] = []
        self._start = time.monotonic()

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
        elapsed = round(time.monotonic() - self._start, 3)
        self.frames.append({"t": elapsed, "dir": direction, "hex": bytes(frame).hex()})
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

    def timed_frames(self) -> list[dict[str, Any]]:
        """Frames as logged entries store them: relative time, direction and hex."""
        return [
            {"t": row["t"], "dir": row["dir"], "hex": row["hex"]} for row in self.frames
        ]


def json_safe(value: Any) -> Any:
    """Return a JSON-round-trippable copy of decoded metrics."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (str,)):
        return value
    return str(value)


def log_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Sensor attributes for the debug log: counts, span, frames and opcodes."""
    counts: dict[str, int] = {}
    total_frames = 0
    unknown: set[str] = set()
    times = [str(e.get("time")) for e in entries if e.get("time")]
    for entry in entries:
        kind = str(entry.get("kind") or "unknown")
        counts[kind] = counts.get(kind, 0) + 1
        total_frames += len(entry.get("frames") or [])
        for row in entry.get("frames") or []:
            hex_value = str(row.get("hex") or "")
            if hex_value and row.get("dir") == "rx":
                opcode = int(hex_value[:2], 16)
                if opcode not in KNOWN_OPCODES:
                    unknown.add(f"0x{opcode:02x}")
    return {
        "count": len(entries),
        "counts_by_kind": counts,
        "oldest": min(times) if times else None,
        "newest": max(times) if times else None,
        "total_frames": total_frames,
        "unknown_opcodes": sorted(unknown),
    }