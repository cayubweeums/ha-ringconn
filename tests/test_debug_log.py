"""Rolling debug log: trimming caps, probe start/stop frames, debug-off gating."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from conftest import load_module
from test_session_run import FakeRing

debug = load_module("debug")
protocol = load_module("protocol")
session_mod = load_module("session")


def _entry(age_days: float, hex_chars: int) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "time": (now - timedelta(days=age_days)).isoformat(),
        "kind": "sync",
        "error": None,
        "metrics": {},
        "frames": [{"t": 0.0, "dir": "rx", "hex": "ab" * (hex_chars // 2)}],
    }


def test_trim_drops_entries_older_than_retention() -> None:
    now = datetime(2026, 1, 15, tzinfo=timezone.utc)
    fresh = _entry(1.0, 4)
    stale = {"time": (now - timedelta(days=15)).isoformat(), "kind": "sync"}
    kept = debug.trim_debug_entries([stale, fresh], now=now)
    assert kept == [fresh]


def test_trim_drops_oldest_first_to_fit_hex_cap() -> None:
    a = _entry(3.0, 600)
    b = _entry(2.0, 600)
    c = _entry(1.0, 600)
    kept = debug.trim_debug_entries([a, b, c], max_hex_chars=1200)
    assert kept == [b, c]


def test_trim_keeps_everything_under_the_cap() -> None:
    entries = [_entry(1.0, 10), _entry(2.0, 10)]
    assert debug.trim_debug_entries(entries, max_hex_chars=8_000_000) == entries


def test_log_summary_counts_kinds_frames_and_span() -> None:
    summary = debug.log_summary(
        [
            {"time": "2026-01-01T00:00:00+00:00", "kind": "sync", "frames": [{"dir": "rx", "hex": "99ff"}]},
            {"time": "2026-01-02T00:00:00+00:00", "kind": "probe_ppg", "frames": []},
        ]
    )
    assert summary["count"] == 2
    assert summary["counts_by_kind"] == {"sync": 1, "probe_ppg": 1}
    assert summary["total_frames"] == 1
    assert summary["unknown_opcodes"] == ["0x99"]


def test_debug_off_stores_nothing() -> None:
    async def run() -> None:
        log = debug.DebugLog(enabled=False)
        calls: list[list] = []

        async def persist(entries):  # noqa: ANN001
            calls.append(entries)

        await log.append({"kind": "sync"}, persist=persist)
        await log.restore([{"kind": "sync"}])
        assert log.entries == []
        assert calls == []

    asyncio.run(run())


def test_debug_on_appends_restores_and_persists() -> None:
    async def run() -> None:
        saved: list[list] = []

        async def persist(entries):  # noqa: ANN001
            saved.append(entries)

        older, newer = _entry(2.0, 4), _entry(1.0, 4)
        log = debug.DebugLog(enabled=True)
        await log.restore([older])
        await log.append(newer, persist=persist)
        assert log.entries == [older, newer]
        assert saved == [[older, newer]]

    asyncio.run(run())


class _Ring(FakeRing):
    def __init__(self, fail_on_stream: bool = False) -> None:
        super().__init__()
        self.fail_on_stream = fail_on_stream

    async def write_gatt_char(self, _uuid, frame: bytes, response: bool = True) -> None:
        if self.fail_on_stream and bytes(frame) == protocol.PPG_PROBE_STREAM:
            raise RuntimeError("stream command failed")
        await super().write_gatt_char(_uuid, frame, response)


def test_ppg_probe_sends_start_then_stop_frames() -> None:
    ring = _Ring()
    cap = debug.FrameCapture(enabled=True)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        capture=cap,
        probe_settle_s=0.0,
        probe_collect_s=0.0,
    )
    asyncio.run(asyncio.wait_for(sess.run(command="probe_ppg"), timeout=5))
    assert protocol.PPG_PROBE_START in ring.writes
    # Stop frame always goes out, right after collection ends.
    assert ring.writes.index(protocol.PROBE_STOP) > ring.writes.index(protocol.PPG_PROBE_START)


def test_probe_sends_stop_frame_even_when_collection_raises() -> None:
    ring = _Ring(fail_on_stream=True)
    cap = debug.FrameCapture(enabled=True)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        capture=cap,
        probe_settle_s=0.0,
        probe_collect_s=0.0,
    )
    with pytest.raises(RuntimeError, match="stream command failed"):
        asyncio.run(asyncio.wait_for(sess.run(command="probe_ppg"), timeout=5))
    assert ring.writes[-1] == protocol.PROBE_STOP


def test_workout_probe_starts_and_stops_with_known_opcodes() -> None:
    assert 0x4E in debug.KNOWN_OPCODES
    assert 0x12 in debug.KNOWN_OPCODES
    assert protocol.WORKOUT_PROBE_START == bytes([0x06, 0x03, 0x07, 0x04, 0x00])


def test_frame_capture_stamps_relative_time_and_no_0x05_commands() -> None:
    ring = _Ring()
    cap = debug.FrameCapture(enabled=True)
    sess = session_mod.RingConnSession(
        ring,
        address="F8:79:99:25:12:3C",
        persist_page=lambda _page: None,
        capture=cap,
        probe_settle_s=0.0,
        probe_collect_s=0.0,
    )
    asyncio.run(asyncio.wait_for(sess.run(command="probe_accel"), timeout=5))
    assert not any(frame[0] == 0x05 for frame in ring.writes)
    timed = cap.timed_frames()
    assert timed and all(isinstance(row["t"], float) for row in timed)
