"""Sleep-session detection from the 0x4c epoch stream. Pure logic, no HA imports.

Facts this relies on (see docs/SOURCES.md):
- Each 0x4c record is a 150 s epoch; the counter is seconds in sync-cursor
  space (OpenCircuit PROTOCOL.md §5.6: +0x96 step = 150 s).
- Sleep-vitals classification is structural, not value-banded (OpenCircuit
  #39): a record carries sleep data iff it measured something beyond the idle
  template. Value-gating SpO2 at 87% would drop real desaturations, so any
  measured vital counts.
- While the ring runs its sleep-measurement program it takes an SpO2 reading
  every 300 s, so sleep-vitals epochs inter-arrive at ~300 s and the pattern
  stops at final wake (OpenCircuit #190). The duty-cycle witness below is
  calibrated to that cadence; thresholds are constants, tunable without
  touching callers.
"""

from __future__ import annotations

import statistics

from .protocol import COUNTER_EPOCH
from .sleep_stages import classify, hypnogram

EPOCH_SECONDS = 150
# "In progress" while the newest SpO2-measured epoch is recent. 300 s vitals
# cadence x 6 gives margin for missed syncs without masking a wake. Callers
# with long scan intervals pass a wider window (max of this and 2x interval).
SLEEP_STALE_S = 1800
# SpO2 gap that ends a night. Brief wake-ups must not split it (ringlink merges
# across 30 min); unbounded continuity produced RingLink's 32-hour "night".
SESSION_GAP_S = 1800
# A run needs >= ~40 min of vitals coverage before it is called a session;
# stray single epochs (pocket measurements) should not post as sleep.
MIN_SESSION_EPOCHS = 8
# Sporadic daytime SpO2 readings can chain across gaps; the sleep program runs
# at ~12 per hour, so require a third of that over the whole run.
MIN_SPO2_PER_HOUR = 4
# Window over which SpO2 coverage is counted for the duty-cycle witness.
SLEEP_WINDOW_S = 3600
# >= 6 SpO2-measured epochs per hour ~= half the 300 s program cadence; bridges
# missed syncs without accepting daytime spontaneous measurements.
MIN_SPO2_EPOCHS = 6
# Bounded buffer of recent decoded epochs (memory only; the raw pages stay
# persisted by the coordinator's store). 4096 x 150 s is about a week.
BUFFER_MAX = 4096

_VITAL_KEYS = ("heart_rate", "hrv_rmssd", "spo2", "respiratory_rate")


def _unix(epoch: dict) -> int:
    return epoch["counter"] + COUNTER_EPOCH


def group_sessions(vitals_epochs: list[dict]) -> list[list[dict]]:
    """Split counter-ordered epochs into sessions at gaps > SESSION_GAP_S."""
    sessions: list[list[dict]] = []
    current: list[dict] = []
    for epoch in vitals_epochs:
        if current and _unix(epoch) - _unix(current[-1]) > SESSION_GAP_S:
            sessions.append(current)
            current = []
        current.append(epoch)
    sessions.append(current)
    return [run for run in sessions if len(run) >= MIN_SESSION_EPOCHS]


def summarize(session_epochs: list[dict]) -> dict:
    """Return one session: window, estimated stages and measured aggregates."""
    first = _unix(session_epochs[0])
    last = _unix(session_epochs[-1])
    # Dedupe/sort so stage assignment is safe for direct callers too.
    uniq: dict[int, dict] = {}
    for epoch in session_epochs:
        uniq.setdefault(epoch["counter"], epoch)
    ordered = [uniq[counter] for counter in sorted(uniq)]
    stages = classify(ordered)
    summary: dict = {
        "start_unix": first,
        "end_unix": last + EPOCH_SECONDS,
        "duration_min": round((last - first + EPOCH_SECONDS) / 60.0, 1),
        "epochs": len(session_epochs),
        **hypnogram(session_epochs),
    }
    summary["asleep_min"] = round(
        summary["deep_min"] + summary["rem_min"] + summary["light_min"], 1
    )
    for key in _VITAL_KEYS:
        values = [e[key] for e in session_epochs if e.get(key) is not None]
        if values:
            summary[f"avg_{key}"] = round(sum(values) / len(values), 1)
            summary[f"min_{key}"] = min(values)
            summary[f"max_{key}"] = max(values)
    # Median breathing rate over the asleep (non-awake) epochs; None when no
    # epoch measured it.
    asleep_rr = [
        e["respiratory_rate"]
        for e, stage in zip(ordered, stages)
        if stage != "awake" and e.get("respiratory_rate") is not None
    ]
    summary["respiratory_rate"] = (
        round(statistics.median(asleep_rr), 1) if asleep_rr else None
    )
    return summary


def observe(
    epochs: list[dict], now_unix: int, *, stale_s: int = SLEEP_STALE_S
) -> dict:
    """Return {"sleep_in_progress": bool, "sessions": [summary, ...]}.

    Sessions are bounded by the SpO2 program (the ring's sleep marker); every
    epoch inside those bounds feeds the stages. An ongoing night is included
    and simply grows on later syncs.
    """
    ordered = sorted({e["counter"]: e for e in epochs}.values(), key=_unix)
    spo2 = [e for e in ordered if e.get("spo2") is not None]
    recent = [e for e in spo2 if now_unix - _unix(e) <= min(stale_s, SLEEP_WINDOW_S)]

    sessions = []
    for run in group_sessions(spo2):
        start, end = _unix(run[0]), _unix(run[-1])
        if len(run) * 3600 < MIN_SPO2_PER_HOUR * (end - start + EPOCH_SECONDS):
            continue
        sessions.append(summarize([e for e in ordered if start <= _unix(e) <= end]))
    return {"sleep_in_progress": len(recent) >= MIN_SPO2_EPOCHS, "sessions": sessions}
