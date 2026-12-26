"""Estimate sleep stages from per-epoch ring signals."""

from __future__ import annotations

from .protocol import COUNTER_EPOCH

EPOCH_SECONDS = 150
STAGES = ("awake", "rem", "light", "deep")
MOTION_RESTLESS = 6
MOTION_AWAKE = 20
REM_ONSET_S = 4200


def _pct(sorted_vals: list, p: float) -> float:
    """Linear-interpolated percentile of a sorted list."""
    k = (len(sorted_vals) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def _median(sorted_vals: list) -> float:
    n = len(sorted_vals)
    m = n // 2
    if n % 2:
        return float(sorted_vals[m])
    return (sorted_vals[m - 1] + sorted_vals[m]) / 2.0


def classify(epochs: list[dict]) -> list[str]:
    """Assign one estimated stage per epoch (epochs must be sorted by counter)."""
    if not epochs:
        return []
    hrs = sorted(e["heart_rate"] for e in epochs if e.get("heart_rate") is not None)
    hrvs = sorted(e["hrv_rmssd"] for e in epochs if e.get("hrv_rmssd") is not None)
    p30 = _pct(hrs, 30.0) if hrs else None
    p70 = _pct(hrs, 70.0) if hrs else None
    med_hrv = _median(hrvs) if hrvs else None
    flat_hr = bool(hrs) and p30 == p70
    first_counter = epochs[0]["counter"]

    def raw(e: dict) -> str:
        motion = e.get("motion")
        if motion is not None and motion > MOTION_AWAKE:
            return "awake"
        if motion is not None and motion > MOTION_RESTLESS:
            return "light"
        hr = e.get("heart_rate")
        if hr is None or flat_hr:
            return "light"
        hrv = e.get("hrv_rmssd")
        if hr <= p30 and (hrv is None or hrv >= med_hrv):
            return "deep"
        if hr >= p70 and (e["counter"] - first_counter) >= REM_ONSET_S:
            return "rem"
        return "light"

    stages = [raw(e) for e in epochs]

    smoothed = []
    for i, st in enumerate(stages):
        prev_gap = i > 0 and epochs[i]["counter"] - epochs[i - 1]["counter"] == EPOCH_SECONDS
        next_gap = i < len(epochs) - 1 and epochs[i + 1]["counter"] - epochs[i]["counter"] == EPOCH_SECONDS
        if st != "awake" and prev_gap and next_gap and stages[i - 1] == stages[i + 1] != st:
            smoothed.append(stages[i - 1])
        else:
            smoothed.append(st)
    return smoothed


def hypnogram(epochs: list[dict]) -> dict:
    """Build a hypnogram: merged, clamped segments plus per-stage minute totals."""
    out = {"stages": [], "awake_min": 0.0, "rem_min": 0.0, "light_min": 0.0, "deep_min": 0.0}
    if not epochs:
        return out

    uniq = []
    seen = set()
    for e in sorted(epochs, key=lambda x: x["counter"]):
        if e["counter"] in seen:
            continue
        seen.add(e["counter"])
        uniq.append(e)

    stages = classify(uniq)
    segments: list[tuple[int, int, str]] = []
    for i, e in enumerate(uniq):
        start = e["counter"] + COUNTER_EPOCH
        end = start + EPOCH_SECONDS
        if i + 1 < len(uniq):
            end = min(end, uniq[i + 1]["counter"] + COUNTER_EPOCH)
        if segments and segments[-1][2] == stages[i] and segments[-1][1] == start:
            segments[-1] = (segments[-1][0], end, stages[i])
        else:
            segments.append((start, end, stages[i]))

    totals = {s: 0.0 for s in STAGES}
    for start, end, stage in segments:
        out["stages"].append({"stage": stage, "start": start, "end": end})
        totals[stage] += (end - start) / 60.0
    for s in STAGES:
        out[f"{s}_min"] = round(totals[s], 1)
    return out