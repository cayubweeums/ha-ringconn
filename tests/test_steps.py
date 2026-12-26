import json
from datetime import datetime, time, timezone

from conftest import load_module

steps = load_module("steps")


def at(hour, minute=0):
    return datetime(2026, 12, 26, hour, minute, tzinfo=timezone.utc)


def prev_state(total, raw, when):
    return {"day": when.strftime("%Y-%m-%d"), "total": total, "raw": raw, "at": when.timestamp()}


def test_no_state_total_is_raw():
    now = at(8, 30)
    assert steps.fold_steps(None, 42, now) == {
        "day": "2026-12-26",
        "buckets": {str(int(now.timestamp() // 900)): 42},
        "carry": 0,
        "total": 42,
        "raw": 42,
        "at": float(now.timestamp()),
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


def test_walk_across_buckets():
    state = steps.fold_steps(None, 500, at(10, 5))
    assert state["total"] == 500
    state = steps.fold_steps(state, 800, at(10, 12))
    assert state["total"] == 800
    state = steps.fold_steps(state, 900, at(10, 40))
    assert state["total"] == 1700


def test_raw_decrease_keeps_bucket_max():
    # A reset within the same bucket must not lower what is already counted.
    out = steps.fold_steps(prev_state(800, 500, at(10, 5)), 300, at(10, 9))
    assert out["total"] == 800


def test_history_block_fills_missed_bucket():
    now = at(10, 30)
    bucket_end = float(int(now.timestamp() // 900) * 900 + 899)
    out = steps.fold_steps(None, None, now, blocks=[(bucket_end, 250)])
    assert out["total"] == 250


def test_block_and_live_read_same_bucket_not_double_counted():
    now = at(10, 30)
    bucket_end = float(int(now.timestamp() // 900) * 900 + 899)
    out = steps.fold_steps(None, 300, now, blocks=[(bucket_end, 500)])
    assert out["total"] == 500


def test_yesterday_block_is_ignored():
    now = at(0, 10)
    yesterday_end = float(now.timestamp() - 86400 + 899)
    out = steps.fold_steps(None, None, now, blocks=[(yesterday_end, 900)])
    assert out["total"] == 0


def test_lagged_raw_from_another_day_is_not_counted():
    # Ring reports at 00:01 what really happened before midnight.
    prev = {"day": "2026-12-25", "total": 700, "raw": 400,
            "at": datetime(2026, 12, 25, 23, 50, tzinfo=timezone.utc).timestamp()}
    out = steps.fold_steps(prev, 460, at(0, 1))
    assert out["total"] == 0


def test_json_round_trip():
    state = steps.fold_steps(None, 500, at(10, 5))
    restored = json.loads(json.dumps(state))
    assert steps.fold_steps(restored, 620, at(10, 9)) == steps.fold_steps(state, 620, at(10, 9))


def test_poll_lands_just_before_the_bucket_ends():
    # 10:07:00 with a 15 min interval -> 10:14:00, then every quarter after.
    assert steps.next_poll_seconds(at(10, 7), 900, 1800, time(22), time(7), True) == 420
    assert steps.next_poll_seconds(at(10, 14), 900, 1800, time(22), time(7), True) == 900
    # A short interval polls as configured until the boundary is closer.
    assert steps.next_poll_seconds(at(10, 2), 300, 1800, time(22), time(7), True) == 300
    assert steps.next_poll_seconds(at(10, 11), 300, 1800, time(22), time(7), True) == 180


def test_awake_polls_at_interval_without_step_sync():
    # Quarter-hour alignment only applies while awake and step_sync is on.
    assert steps.next_poll_seconds(at(10, 7), 900, 1800, time(22), time(7), False) == 900


def test_inside_sleep_window_uses_sleep_interval():
    # 23:00 is inside [22:00, 07:00): min(1800, seconds to end), floored at 60.
    assert steps.next_poll_seconds(at(23, 0), 900, 1800, time(22), time(7), True) == 1800


def test_sleep_window_never_syncs_past_its_end():
    # 06:59:30 inside the window; 30s left until end clamps up to the floor.
    late = datetime(2026, 12, 26, 6, 59, 30, tzinfo=timezone.utc)
    assert steps.next_poll_seconds(late, 900, 1800, time(22), time(7), True) == 60


def test_cross_midnight_window_and_wakeup_cap():
    # At 05:00 inside the crossing window -> sleep interval.
    assert steps.next_poll_seconds(at(5, 0), 900, 1800, time(22), time(7), True) == 1800
    # At 21:30 outside; awake interval capped at 30 min before the 22:00 start.
    assert steps.next_poll_seconds(at(21, 30), 900, 1800, time(22), time(7), False) == 900
    # At 21:59:30 outside; only 30s to sleep_start clamps up to the floor.
    almost = datetime(2026, 12, 26, 21, 59, 30, tzinfo=timezone.utc)
    assert steps.next_poll_seconds(almost, 900, 1800, time(22), time(7), False) == 60


def test_start_equals_end_disables_sleep_window():
    # No window at all: the awake interval and step alignment apply at any hour.
    assert steps.next_poll_seconds(at(23, 0), 900, 1800, time(23), time(23), False) == 900
    assert steps.next_poll_seconds(at(6, 59), 900, 1800, time(6), time(6), True) == 900

