"""Poll interval defaults to 15 minutes and is read from integration options."""

from __future__ import annotations

from pathlib import Path

from conftest import load_module

const = load_module("const")
ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "ringconn"


def test_scan_interval_defaults_to_fifteen_minutes() -> None:
    assert const.DEFAULT_SCAN_INTERVAL_MIN == 15
    assert const.scan_interval_minutes(None) == 15
    assert const.scan_interval_minutes({}) == 15
    assert const.scan_interval_minutes({"debug": True}) == 15


def test_scan_interval_uses_configured_minutes() -> None:
    assert const.scan_interval_minutes({"scan_interval": 30}) == 30
    assert const.scan_interval_minutes({"scan_interval": "45"}) == 45


def test_scan_interval_clamps_out_of_range_and_invalid_values() -> None:
    assert const.scan_interval_minutes({"scan_interval": 1}) == const.MIN_SCAN_INTERVAL_MIN
    assert const.scan_interval_minutes({"scan_interval": 999}) == const.MAX_SCAN_INTERVAL_MIN
    assert const.scan_interval_minutes({"scan_interval": "nope"}) == 15


def test_options_flow_exposes_scan_interval() -> None:
    text = (PKG / "config_flow.py").read_text()
    assert "CONF_SCAN_INTERVAL" in text
    assert "scan_interval_minutes" in text


def test_coordinator_uses_configured_scan_interval() -> None:
    init = (PKG / "__init__.py").read_text()
    coordinator = (PKG / "coordinator.py").read_text()
    assert "scan_interval_minutes" in init
    assert "scan_interval_min" in coordinator


def test_history_retention_days() -> None:
    days = load_module("const").history_retention_days
    assert days(None) == 90
    assert days({"history_retention_days": 30}) == 30
    assert days({"history_retention_days": "junk"}) == 90
    assert days({"history_retention_days": 0}) == 1
    assert days({"keep_history_forever": True, "history_retention_days": 30}) is None
