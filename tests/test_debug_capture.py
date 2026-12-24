"""Debug capture stays empty unless debug mode is on, then records every frame."""

from __future__ import annotations

from conftest import load_module

debug = load_module("debug")


def test_debug_disabled_by_default() -> None:
    assert debug.debug_enabled({}) is False
    assert debug.debug_enabled(None) is False
    assert debug.debug_enabled({"debug": False}) is False


def test_debug_enabled_only_when_option_true() -> None:
    assert debug.debug_enabled({"debug": True}) is True


def test_capture_records_nothing_when_debug_off() -> None:
    cap = debug.FrameCapture(enabled=False)
    cap.tx(bytes([0x01, 0x00, 0x00]))
    cap.rx(bytes([0x81, 0x00, 0x2A, 0xAB]))
    cap.note_unknown(0x99)
    assert cap.frames == []
    assert cap.unknown_opcodes == []
    assert cap.summary() == {}


def test_capture_records_tx_rx_and_unknown_opcodes_when_debug_on() -> None:
    cap = debug.FrameCapture(enabled=True)
    cap.tx(bytes([0x07, 0x00, 0x00]))
    cap.rx(bytes([0x99, 0x01, 0x02]))
    cap.note_unknown(0x99)
    assert [row["dir"] for row in cap.frames] == ["tx", "rx"]
    assert cap.frames[0]["hex"] == "070000"
    assert cap.frames[1]["hex"] == "990102"
    assert cap.unknown_opcodes == ["0x99"]
    summary = cap.summary()
    assert summary["debug_frame_count"] == 2
    assert summary["debug_unknown_opcodes"] == "0x99"
    assert summary["debug_last_rx"] == "990102"


def test_debug_sensor_keys_hidden_unless_debug_on() -> None:
    assert debug.debug_sensor_keys(False) == ()
    keys = debug.debug_sensor_keys(True)
    assert "debug_sync_ok" in keys
    assert "debug_unknown_opcodes" in keys
    assert "debug_frame_count" in keys
