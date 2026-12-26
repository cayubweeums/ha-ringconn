"""Summarise the RingConn event log collected in debug mode.

Usage: python tools/analyze_log.py /config/ringconn_logs   (stdlib only)

Each section answers one question about where to improve the integration next.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


def load(directory: Path) -> list[dict]:
    rows = []
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # a line cut off by a restart
    return sorted(rows, key=lambda row: row.get("ts", 0))


def _spread(values: list[float]) -> str:
    if not values:
        return "none"
    ordered = sorted(values)
    return (
        f"n={len(ordered)} median={statistics.median(ordered):.1f} "
        f"p90={ordered[int(0.9 * (len(ordered) - 1))]:.1f} max={ordered[-1]:.1f}"
    )


def report(rows: list[dict]) -> str:
    if not rows:
        return "No events. Is debug mode on?"
    out: list[str] = []
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_kind[row["kind"]].append(row)
    span = rows[-1]["ts"] - rows[0]["ts"]

    def section(title: str) -> None:
        out.append(f"\n== {title} ==")

    def when(ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")

    out.append(f"{len(rows)} events over {span / 3600:.1f} h ({when(rows[0]['ts'])} to {when(rows[-1]['ts'])})")
    out.append(f"restarts: {max(len(by_kind['start']) - 1, 0)}")

    section("Link: how much of the time was it up?")
    held = [row["held_s"] for row in by_kind["disconnected"]]
    up_since, up = None, 0.0
    for row in rows:
        if row["kind"] == "connected":
            up_since = row["ts"]
        elif row["kind"] in ("disconnected", "start") and up_since is not None:
            up += row["ts"] - up_since if row["kind"] == "disconnected" else 0
            up_since = None
    if up_since is not None:
        up += rows[-1]["ts"] - up_since
    out.append(f"connected {100 * up / span if span else 0:.0f}% of the time")
    out.append(f"seconds held: {_spread(held)}")
    out.append(f"why it ended: {dict(Counter(r['reason'] for r in by_kind['disconnected']))}")

    section("Adapters: which one works?")
    ok = Counter(row.get("source") for row in by_kind["connected"])
    failed = Counter(row.get("source") for row in by_kind["open_failed"])
    for source in sorted(set(ok) | set(failed), key=str):
        seconds = [r["seconds"] for r in by_kind["connected"] if r.get("source") == source]
        out.append(f"{source}: connected {ok[source]}, failed after GATT {failed[source]}, seconds {_spread(seconds)}")
    out.append(f"connect errors: {dict(Counter(r['error'][:90] for r in by_kind['connect_failed']).most_common(8))}")
    seen: dict[str, list] = defaultdict(list)
    for row in by_kind["connect_attempt"]:
        for adapter in row.get("adapters") or []:
            seen[str(adapter.get("name") or adapter.get("source"))].append(adapter)
    for name, adapters in sorted(seen.items()):
        signal = [a["rssi"] for a in adapters if a.get("rssi") is not None]
        full = sum(a.get("free_slots") == 0 for a in adapters)
        out.append(f"{name}: in range at {len(adapters)} attempts, RSSI {_spread(signal)}, no free slot {full} times")

    section("Reconnects: does listening for the broadcast help?")
    out.append(f"syncs by trigger: {dict(Counter(r['trigger'] for r in by_kind['sync_start']))}")
    gaps: dict[str, list] = defaultdict(list)
    lost = None
    trigger = "?"
    for row in rows:
        if row["kind"] == "disconnected" and row["reason"] not in ("unload", "not_keeping"):
            lost = row["ts"]
        elif row["kind"] == "sync_start":
            trigger = row["trigger"]
        elif row["kind"] == "connected" and lost is not None:
            gaps[trigger].append(row["ts"] - lost)
            lost = None
    for name, values in sorted(gaps.items()):
        out.append(f"seconds offline, recovered by {name}: {_spread(values)}")

    section("Broadcast: can anything be read without connecting?")
    adverts = by_kind["advert"]
    out.append(f"{len(adverts)} logged, {sum(bool(r.get('while_connected')) for r in adverts)} while connected")
    for field in ("manufacturer_data", "service_data", "name"):
        values = Counter(json.dumps(r.get(field), sort_keys=True) for r in adverts)
        out.append(f"{field}: {len(values)} distinct, most common {values.most_common(5)}")
    out.append(f"marked unavailable: {len(by_kind['unavailable'])} times")

    section("Health of the open link")
    alive = by_kind["keepalive"]
    out.append(f"keepalives: {len(alive)}, failed {sum(not r['ok'] for r in alive)}")
    out.append(f"reply seconds: {_spread([r['seconds'] for r in alive if r['ok']])}")
    failures = Counter(r["error"][:90] for r in by_kind["sync_failed"])
    out.append(f"syncs ok {len(by_kind['sync_ok'])}, failed {sum(failures.values())}: {dict(failures.most_common(8))}")
    out.append(f"sync seconds: {_spread([r['seconds'] for r in by_kind['sync_ok']])}")
    commands = by_kind["command"]
    out.append(f"commands: {dict(Counter(r['how'] for r in commands))}, seconds {_spread([r['seconds'] for r in commands])}")

    section("Battery: does holding the link drain it?")
    readings = [
        (r["ts"], r["telemetry"]["battery"])
        for r in by_kind["keepalive"]
        if (r.get("telemetry") or {}).get("battery") is not None
    ] + [
        (r["ts"], r["metrics"]["battery"])
        for r in by_kind["sync_ok"]
        if r.get("metrics", {}).get("battery") is not None
    ]
    readings.sort()
    drop = hours = 0.0
    for (t0, a), (t1, b) in zip(readings, readings[1:]):
        # Skip charging and long holes, so this is discharge while worn or idle.
        if b <= a and t1 - t0 < 3600:
            drop, hours = drop + a - b, hours + (t1 - t0) / 3600
    keep = by_kind["start"][-1].get("keep_connected") if by_kind["start"] else "?"
    out.append(
        f"keep_connected={keep}: {drop:.0f}% used over {hours:.1f} h"
        + (f" = {24 * drop / hours:.0f}%/day" if hours >= 6 else " (need 6 h for a rate)")
    )

    section("Frames: what is the ring sending that is not used?")
    opcodes = Counter(r["hex"][:2] for r in by_kind["frame"] if r["dir"] == "rx" and r["hex"])
    out.append(f"received, by first byte: {dict(opcodes.most_common())}")
    unknown = Counter(
        str(r["metrics"]["debug_unknown_opcodes"])
        for r in by_kind["sync_ok"]
        if r.get("metrics", {}).get("debug_unknown_opcodes")
    )
    if unknown:
        out.append(f"opcodes the decoder does not know, per sync: {dict(unknown.most_common(10))}")
    return "\n".join(out)


if __name__ == "__main__":
    print(report(load(Path(sys.argv[1]))))
