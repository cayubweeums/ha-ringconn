"""Stored nights: merge re-computed sessions and apply retention. No HA imports."""

from __future__ import annotations

DAY_SECONDS = 86400


def _overlaps(a: dict, b: dict) -> bool:
    return a["start_unix"] < b["end_unix"] and b["start_unix"] < a["end_unix"]


def merge(
    history: list[dict],
    sessions: list[dict],
    now_unix: int,
    retention_days: int | None,
) -> list[dict]:
    """Return history, oldest first, updated with `sessions`.

    A night is re-computed on every sync. The version built from more epochs
    wins, so a buffer that has since lost old epochs never truncates a night.
    `retention_days` of None keeps everything.
    """
    merged = list(history)
    for session in sessions:
        clashes = [old for old in merged if _overlaps(old, session)]
        if any(old["epochs"] > session["epochs"] for old in clashes):
            continue
        merged = [old for old in merged if old not in clashes] + [session]
    if retention_days is not None:
        cutoff = now_unix - retention_days * DAY_SECONDS
        merged = [night for night in merged if night["end_unix"] >= cutoff]
    return sorted(merged, key=lambda night: night["start_unix"])
