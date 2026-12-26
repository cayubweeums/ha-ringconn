"""The long-run event log."""

from __future__ import annotations

import json

from conftest import load_module

eventlog = load_module("eventlog")


def test_disabled_log_keeps_nothing(tmp_path) -> None:
    log = eventlog.EventLog(tmp_path, "ring", enabled=False)
    log.emit("frame", hex="00")
    log.write(log.take())
    assert not list(tmp_path.iterdir())


def test_events_are_appended_as_json_lines(tmp_path) -> None:
    log = eventlog.EventLog(tmp_path, "ring", enabled=True)
    log.emit("sync_start", trigger="timer")
    log.write(log.take())
    log.emit("sync_ok", seconds=1.5)
    log.write(log.take())
    (path,) = tmp_path.glob("ring-*.jsonl")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["kind"] for row in rows] == ["sync_start", "sync_ok"]
    assert rows[0]["trigger"] == "timer" and rows[0]["ts"] > 0


def test_old_and_oversized_files_are_pruned(tmp_path, monkeypatch) -> None:
    log = eventlog.EventLog(tmp_path, "ring", enabled=True)
    for day in ("2000-01-01", "2999-01-01", "2999-01-02"):
        (tmp_path / f"ring-{day}.jsonl").write_text("x" * 100)
    log.prune()
    assert [p.name for p in sorted(tmp_path.iterdir())] == [
        "ring-2999-01-01.jsonl",
        "ring-2999-01-02.jsonl",
    ]
    monkeypatch.setattr(eventlog, "MAX_TOTAL_BYTES", 10)
    log.prune()
    # The newest file survives even when it alone is over the cap.
    assert [p.name for p in tmp_path.iterdir()] == ["ring-2999-01-02.jsonl"]
