"""Fold the ring's quarter-hour step counter into a running daily total."""
from __future__ import annotations

from datetime import datetime


def fold_steps(state: dict | None, raw: int, now: datetime) -> dict:
    """Return new JSON-serialisable state from the last reading and `raw`.

    `now` must be timezone-aware local time. The ring counts steps within
    the current wall-clock quarter hour and clears at :00/:15/:30/:45.
    """
    unix = float(now.timestamp())
    day = now.strftime("%Y-%m-%d")
    if state is None or state["day"] != day:
        total = raw
    else:
        prev_raw = int(state["raw"])
        prev_at = float(state["at"])
        prev_total = int(state["total"])
        if raw < prev_raw:
            total = prev_total + raw  # ring reset; this bucket's count only
        else:
            # ponytail: int(unix // 900) is fine for whole-hour time zones;
            # half-hour offsets would shift the :00/:15/:30/:45 boundaries.
            bucket = int(unix // 900)
            prev_bucket = int(prev_at // 900)
            if bucket == prev_bucket:
                total = prev_total + raw - prev_raw
            elif unix - bucket * 900 < 120 and unix - prev_at < 900:
                # Ring may lag the wall clock and still report the old bucket.
                total = prev_total + raw - prev_raw
            else:
                total = prev_total + raw  # genuinely new bucket
    return {"day": day, "total": total, "raw": raw, "at": unix}


def next_poll_seconds(now_unix: float, interval_s: int, lead_s: int = 60) -> int:
    """Return the delay to the next sync, landing one just before a bucket ends.

    Whatever is walked in a quarter hour is lost once the ring clears it, so
    read the counter as late in the bucket as is safe.
    """
    boundary = (int(now_unix + lead_s + 30) // 900 + 1) * 900
    return min(interval_s, int(boundary - lead_s - now_unix))
