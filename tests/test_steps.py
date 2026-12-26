import json
from datetime import datetime, timezone

from conftest import load_module

steps = load_module("steps")


def at(hour, minute=0):
    return datetime(2026, 12, 26, hour, minute, tzinfo=timezone.utc)


def prev_state(total, raw, when):
    return {"day": when.strftime("%Y-%m-%d"), "total": total, "raw": raw, "at": when.timestamp()}


def test_no_state_total_is_raw():
    now = at(8, 30)
    assert steps.fold_steps(None, 42, now) == {
        "day": "2026-12-26", "total": 42, "raw": 42, "at": float(now.timestamp()),
    }


def test_day_change_restarts_total():
    prev = {"day": "2026-12-25", "total": 5000, "raw": 900,
            "at": datetime(2026, 12, 25, 23, 50, tzinfo=timezone.utc).timestamp()}
    out = steps.fold_steps(prev, 137, at(0, 3))
    assert out["total"] == 137
    assert out["day"] == "2026-12-26"


def test_same_bucket_adds_only_delta():
    out = steps.fold_steps(prev_state(800, 500, at(10, 5)), 620, at(10, 9))
    assert out["total"] == 800 + 120


def test_ring_may_lag_within_grace_window():
    # Previous reading just before the :15 boundary; now 60s into the new one.
    out = steps.fold_steps(prev_state(700, 400, at(10, 14)), 460, at(10, 16))
    assert out["total"] == 700 + 60


def test_past_grace_window_adds_full_raw():
    out = steps.fold_steps(prev_state(700, 400, at(10, 12)), 900, at(10, 40))
    assert out["total"] == 700 + 900


def test_stale_previous_reading_adds_full_raw():
    # Only 60s past the boundary, but the previous reading is >15 min old.
    out = steps.fold_steps(prev_state(700, 400, at(9, 50)), 300, at(10, 16))
    assert out["total"] == 700 + 300


def test_raw_decrease_adds_raw():
    out = steps.fold_steps(prev_state(800, 500, at(10, 5)), 300, at(10, 9))
    assert out["total"] == 800 + 300


def test_walk_across_buckets():
    state = steps.fold_steps(None, 500, at(10, 5))
    assert state["total"] == 500
    state = steps.fold_steps(state, 800, at(10, 12))
    assert state["total"] == 800
    state = steps.fold_steps(state, 900, at(10, 40))
    assert state["total"] == 1700


def test_json_round_trip():
    state = steps.fold_steps(None, 500, at(10, 5))
    restored = json.loads(json.dumps(state))
    assert steps.fold_steps(restored, 620, at(10, 9)) == steps.fold_steps(state, 620, at(10, 9))


def test_poll_lands_just_before_the_bucket_ends():
    # 10:07:00 with a 15 min interval -> 10:14:00, then every quarter after.
    assert steps.next_poll_seconds(at(10, 7).timestamp(), 900) == 420
    assert steps.next_poll_seconds(at(10, 14).timestamp(), 900) == 900
    # A short interval polls as configured until the boundary is closer.
    assert steps.next_poll_seconds(at(10, 2).timestamp(), 300) == 300
    assert steps.next_poll_seconds(at(10, 11).timestamp(), 300) == 180
