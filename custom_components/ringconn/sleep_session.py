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

from .protocol import COUNTER_EPOCH

EPOCH_SECONDS = 150
# "In progress" while the newest SpO2-measured epoch is recent. 300 s vitals
# cadence x 6 gives margin for missed syncs without masking a wake. Callers
# with long scan intervals pass a wider window (max of this and 2x interval).
SLEEP_STALE_S = 1800
# Consecutive-vitals gap that breaks a session: 3 x the 300 s cadence bridges
# brief dropouts. Unbounded continuity is what produced RingLink's 32-hour
# "night", so sessions must be gap-bounded, not just contiguous.
SESSION_GAP_S = 900
# A run needs >= ~40 min of vitals coverage before it is called a session;
# stray single epochs (pocket measurements) should not post as sleep.
MIN_SESSION_EPOCHS = 8
# Window over which SpO2 coverage is counted for the duty-cycle witness.
SLEEP_WINDOW_S = 3600
# >= 6 SpO2-measured epochs per hour ~= half the 300 s program cadence; bridges
# missed syncs without accepting daytime spontaneous measurements.
MIN_SPO2_EPOCHS = 6
# Bounded buffer of recent decoded vitals epochs (memory only; the raw pages
# stay persisted by the coordinator's store).
BUFFER_MAX = 4096

_VITAL_KEYS = ("heart_rate", "hrv_rmssd", "spo2", "respiratory_rate")


def is_sleep_vitals(epoch: dict) -> bool:
    """Return True iff the epoch measured something beyond the idle template."""
    return any(epoch.get(key) is not None for key in _VITAL_KEYS)


def sleep_vitals(epochs: list[dict]) -> list[dict]:
    return [epoch for epoch in epochs if is_sleep_vitals(epoch)]


def group_sessions(vitals_epochs: list[dict]) -> list[list[dict]]:
    """Split counter-ordered vitals epochs into sessions at gaps > SESSION_GAP_S."""
    sessions: list[list[dict]] = []
    current: list[dict] = []
    prev_unix: int | None = None
    for epoch in vitals_epochs:
        unix = epoch["counter"] + COUNTER_EPOCH
        if prev_unix is not None and unix - prev_unix > SESSION_GAP_S:
            if len(current) >= MIN_SESSION_EPOCHS:
                sessions.append(current)
            current = []
        current.append(epoch)
        prev_unix = unix
    if len(current) >= MIN_SESSION_EPOCHS:
        sessions.append(current)
    return sessions


def summarize(session_epochs: list[dict]) -> dict:
    """Return the posted summary of one session: window plus measured aggregates."""
    first = session_epochs[0]["counter"] + COUNTER_EPOCH
    last = session_epochs[-1]["counter"] + COUNTER_EPOCH
    summary: dict = {
        "start_unix": first,
        "end_unix": last + EPOCH_SECONDS,
        "duration_min": round((last - first + EPOCH_SECONDS) / 60.0, 1),
        "epochs": len(session_epochs),
    }
    for key in _VITAL_KEYS:
        values = [e[key] for e in session_epochs if e.get(key) is not None]
        if values:
            summary[f"avg_{key}"] = round(sum(values) / len(values), 1)
            summary[f"min_{key}"] = min(values)
            summary[f"max_{key}"] = max(values)
    return summary


def observe(
    vitals_epochs: list[dict],
    now_unix: int,
    *,
    posted_end: int | None = None,
    stale_s: int = SLEEP_STALE_S,
) -> dict:
    """Return {"sleep_in_progress": bool, "completed_session": dict | None}.

    completed_session is the most recent *ended* session that qualifies as sleep
    (gap-bounded run with SpO2-program coverage) and has not been posted yet;
    it is None when the run is still going, too short, or already posted.
    """
    epochs = sorted(vitals_epochs, key=lambda e: e["counter"])
    spo2_unix = [
        e["counter"] + COUNTER_EPOCH for e in epochs if e.get("spo2") is not None
    ]
    fresh = [u for u in spo2_unix if now_unix - u <= stale_s]
    in_window = [u for u in fresh if now_unix - u <= SLEEP_WINDOW_S]
    logging_sleep = len(in_window) >= MIN_SPO2_EPOCHS

    completed = None
    for run in group_sessions(epochs):
        last_unix = run[-1]["counter"] + COUNTER_EPOCH
        ended = now_unix - last_unix >= SESSION_GAP_S
        run_spo2 = sum(1 for e in run if e.get("spo2") is not None)
        end_unix = last_unix + EPOCH_SECONDS
        if ended and run_spo2 >= MIN_SPO2_EPOCHS and end_unix != posted_end:
            completed = summarize(run)
    return {"sleep_in_progress": logging_sleep, "completed_session": completed}