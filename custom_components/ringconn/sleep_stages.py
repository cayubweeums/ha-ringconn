"""Estimate sleep stages from per-epoch ring signals.

A small model on heart rate, movement and time into the night (the signals the
wearable literature found useful: Walch 2019; Altini & Kinnunen 2021),
normalised per night, followed by smoothing that knows how stages usually follow
each other. tools/train_sleep_model.py fits it on lab and EEG-headband labels
and writes sleep_weights.py; docs/SLEEP.md has the measured accuracy and limits.
This is an estimate, not a medical measurement. Pure logic, no HA imports.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from math import cos, exp, pi, sin
from operator import mul

from .protocol import COUNTER_EPOCH
from .sleep_weights import MODEL

EPOCH_SECONDS = 150
STAGES = ("awake", "light", "deep", "rem")
# A ring motion slot counts as moving this far above the night's resting level.
# The training data's movement measure differs, so this mapping is uncalibrated.
MOTION_MARGIN = 2


def _mean(values: list) -> float:
    return sum(values) / len(values) if values else 0.0


def _std(values: list) -> float:
    mean = _mean(values)
    return _mean([(v - mean) ** 2 for v in values]) ** 0.5


def _moving(epochs: list[dict]) -> list[float]:
    """Fraction of each epoch's 30 s slots that show movement."""
    slots = sorted(s for e in epochs for s in e.get("motion_slots") or ())
    floor = slots[len(slots) // 10] if slots else 0
    out = []
    for e in epochs:
        if e.get("moving") is not None:
            out.append(e["moving"])
        else:
            own = e.get("motion_slots") or ()
            out.append(_mean([s > floor + MOTION_MARGIN for s in own]))
    return out


def features(epochs: list[dict]) -> list[list[float]]:
    """One feature row per epoch (epochs must be sorted by counter)."""
    if not epochs:
        return []
    counters = [e["counter"] for e in epochs]
    heart = [e.get("heart_rate") for e in epochs]
    rates = sorted(r for r in heart if r is not None)
    floor = rates[len(rates) // 20] if rates else 0
    spread = max(_std(rates), 3.0)
    moving = _moving(epochs)
    first = counters[0]
    moved = [c for c, m in zip(counters, moving) if m > 0]
    rows = []
    for i, now in enumerate(counters):

        def span(before: int, after: int) -> range:
            """Indexes within a time window around this epoch."""
            return range(
                bisect_left(counters, now - before * EPOCH_SECONDS),
                bisect_right(counters, now + after * EPOCH_SECONDS),
            )

        def rates_in(before: int, after: int) -> list:
            return [heart[j] for j in span(before, after) if heart[j] is not None]

        def movement(reach: int) -> float:
            return _mean([moving[j] for j in span(reach, reach)])

        hr = heart[i]

        def level_of(values: list) -> float:
            return (_mean(values) - floor) / spread if values else 0.0

        def against(reach: int) -> float:
            return 0.0 if hr is None else (hr - _mean(rates_in(reach, reach))) / spread

        def variation(reach: int) -> float:
            return _std(rates_in(reach, reach)) / spread

        level = 0.0 if hr is None else (hr - floor) / spread
        hours = (now - first) / 3600.0
        before, after = rates_in(6, 0), rates_in(0, 6)
        last = bisect_right(moved, now)
        since = (now - moved[last - 1]) / 3600.0 if last else hours
        upcoming = bisect_left(moved, now)
        until = (moved[upcoming] - now) / 3600.0 if upcoming < len(moved) else 2.0
        cycle = 2 * pi * hours / 1.5
        rows.append(
            [
                level,
                level * level / 4.0,
                against(10),
                variation(2),
                variation(8),
                moving[i],
                movement(2),
                movement(10),
                hours / 8.0,
                exp(-hours / 1.5),
                1.0 if hr is None else 0.0,
                bisect_left(rates, hr) / len(rates) if hr is not None else 0.5,
                level_of(rates_in(2, 2)),
                level_of(rates_in(10, 10)),
                level_of(rates_in(30, 30)),
                (_mean(after) - _mean(before)) / spread if before and after else 0.0,
                against(2),
                against(30),
                variation(20),
                movement(30),
                min(since, 2.0),
                min(until, 2.0),
                sin(cycle),
                cos(cycle),
            ]
        )
    return rows


def _probabilities(row: list[float], layers: tuple) -> list[float]:
    """Run the dense layers (ReLU between them) and a softmax."""
    values = row
    for number, (weights, bias) in enumerate(layers, 1):
        values = [sum(map(mul, column, values)) + b for column, b in zip(weights, bias)]
        if number < len(layers):
            values = [v if v > 0 else 0.0 for v in values]
    top = max(values)
    scores = [exp(v - top) for v in values]
    total = sum(scores)
    return [s / total for s in scores]


def _smooth(emissions: list[list[float]], counters: list[int], transitions: tuple) -> list[list[float]]:
    """Forward-backward over each gap-free run, so stages follow sleep's order."""
    count = len(emissions)
    linked = [i > 0 and counters[i] - counters[i - 1] == EPOCH_SECONDS for i in range(count)]

    def scaled(values: list) -> list:
        total = sum(values) or 1.0
        return [v / total for v in values]

    forward = []
    for i, emit in enumerate(emissions):
        if linked[i]:
            prior = [sum(p * row[s] for p, row in zip(forward[-1], transitions)) for s in range(len(emit))]
            emit = [p * e for p, e in zip(prior, emit)]
        forward.append(scaled(emit))
    out: list = [None] * count
    backward = [1.0] * len(STAGES)
    for i in range(count - 1, -1, -1):
        out[i] = scaled([f * b for f, b in zip(forward[i], backward)])
        if linked[i]:
            ahead = [e * b for e, b in zip(emissions[i], backward)]
            backward = scaled([sum(map(mul, row, ahead)) for row in transitions])
        else:
            backward = [1.0] * len(STAGES)
    return out


def classify(epochs: list[dict], model: dict | None = None) -> list[str]:
    """Assign one estimated stage per epoch (epochs must be sorted by counter)."""
    if not epochs:
        return []
    model = model or MODEL
    unmeasured = [
        e.get("heart_rate") is None and e.get("moving") is None and not e.get("motion_slots")
        for e in epochs
    ]
    emissions = []
    for blank, row in zip(unmeasured, features(epochs)):
        if blank:
            emissions.append([1.0] * len(STAGES))
            continue
        probs = _probabilities(row, model["layers"])
        emissions.append([p / q for p, q in zip(probs, model["divisor"])])
    smoothed = _smooth(emissions, [e["counter"] for e in epochs], model["transitions"])
    return [
        "light" if blank else STAGES[p.index(max(p))]  # do not invent a stage
        for blank, p in zip(unmeasured, smoothed)
    ]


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
