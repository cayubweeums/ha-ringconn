"""Fold the ring's quarter-hour step counter into a running daily total."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, time


def _seconds_of_day(moment: time) -> int:
    return moment.hour * 3600 + moment.minute * 60 + moment.second


def fold_steps(
    state: dict | None,
    raw: int | None,
    now: datetime,
    blocks: Iterable[tuple[float, int]] = (),
) -> dict:
    """Return new JSON-serialisable state from history blocks and a live reading.

    ``now`` must be timezone-aware local time. The ring counts steps within
    the current wall-clock quarter hour and clears at :00/:15/:30/:45. History
    blocks are ``(end_unix, steps)`` pairs already counted by the ring; they
    only fill buckets for today so late-arriving pages cannot double count.
    """
    unix = float(now.timestamp())
    day = now.strftime("%Y-%m-%d")
    prev_raw = state.get("raw") if isinstance(state, dict) else None
    prev_at = float(state["at"]) if isinstance(state, dict) and "at" in state else 0.0

    if state is None or state.get("day") != day:
        # New day: empty buckets, no carry, drop the previous raw reading.
        buckets: dict[str, int] = {}
        carry = 0
        out_raw: int | None = None
        out_at = 0.0
    elif "buckets" not in state:
        # Old-shape state for the same day: only the current partial bucket's
        # raw reading belongs to a bucket; everything earlier is carried.
        prev_total = int(state["total"])
        if prev_raw is None:
            carry = prev_total
            buckets = {}
        else:
            carry = prev_total - int(prev_raw)
            buckets = {str(int(prev_at // 900)): int(prev_raw)}
        out_raw, out_at = prev_raw, prev_at
    else:
        buckets = {str(k): int(v) for k, v in state["buckets"].items()}
        carry = int(state.get("carry", 0))
        out_raw, out_at = prev_raw, prev_at

    for end_unix, steps in blocks:
        bucket = int((int(end_unix) - 450) // 900)
        if datetime.fromtimestamp(bucket * 900, tz=now.tzinfo).strftime("%Y-%m-%d") != day:
            continue
        key = str(bucket)
        buckets[key] = max(int(buckets.get(key, 0)), int(steps))

    if raw is not None:
        out_raw, out_at = int(raw), unix
        # ponytail: int(unix // 900) is fine for whole-hour time zones;
        # half-hour offsets would shift the :00/:15/:30/:45 boundaries.
        bucket = int(unix // 900)
        lagged = (
            unix - bucket * 900 < 120
            and prev_raw is not None
            and int(prev_raw) > 0
            and int(prev_at // 900) == bucket - 1
            and raw >= int(prev_raw)
        )
        if lagged:
            if state is None or state.get("day") != day:
                pass  # ring lags across midnight; yesterday's steps are not ours
            else:
                key = str(bucket - 1)
                buckets[key] = max(int(buckets.get(key, 0)), int(raw))
        else:
            key = str(bucket)
            buckets[key] = max(int(buckets.get(key, 0)), int(raw))

    return {
        "day": day,
        "buckets": buckets,
        "carry": carry,
        "total": carry + sum(buckets.values()),
        "raw": out_raw,
        "at": float(out_at),
    }


def _in_sleep_window(secs: int, start_s: int, end_s: int) -> bool:
    """Return whether seconds-of-day fall in the half-open window [start, end)."""
    if start_s <= end_s:
        return start_s <= secs < end_s
    return secs >= start_s or secs < end_s  # crosses midnight


def next_poll_seconds(
    now: datetime,
    awake_s: int,
    sleep_s: int,
    sleep_start: time,
    sleep_end: time,
    step_sync: bool,
    lead_s: int = 60,
) -> int:
    """Return the delay to the next sync. `now` must be timezone-aware local time.

    During the sleep window [sleep_start, sleep_end), poll slowly and stop
    shortly before the user wakes up; outside it, poll at awake_s while still
    reading the step counter before each quarter hour ends when step_sync is on.
    An equal start and end means no sleep window at all.
    """
    secs = now.hour * 3600 + now.minute * 60 + now.second
    start_s = _seconds_of_day(sleep_start)
    end_s = _seconds_of_day(sleep_end)

    if sleep_start != sleep_end and _in_sleep_window(secs, start_s, end_s):
        # Never sync past the window's end; stay 60s above the floor at most.
        return max(60, min(sleep_s, (end_s - secs) % 86400))

    delay = awake_s
    if step_sync:
        # Whatever is walked in a quarter hour is lost once the ring clears it,
        # so read the counter as late in the bucket as is safe.
        now_unix = now.timestamp()
        boundary = (int(now_unix + lead_s + 30) // 900 + 1) * 900
        delay = min(delay, int(boundary - lead_s - now_unix))
    if sleep_start != sleep_end:
        # Never sleep past the next sleep_start.
        delay = min(delay, (start_s - secs) % 86400)
    return max(60, delay)
