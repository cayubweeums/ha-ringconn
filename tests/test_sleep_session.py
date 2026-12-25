"""Sleep-session logic: structural classification, gap-bounded sessions, posting."""

from __future__ import annotations

from conftest import load_module

sleep_session = load_module("sleep_session")
protocol = load_module("protocol")


def _epoch_at(unix: int, *, hr=None, hrv=None, spo2=None, rr=None) -> dict:
    return {
        "counter": unix - protocol.COUNTER_EPOCH,
        "heart_rate": hr,
        "hrv_rmssd": hrv,
        "confidence": None,
        "respiratory_rate": rr,
        "spo2": spo2,
    }


def test_classification_is_structural_not_value_banded() -> None:
    # #39: a sub-87% desaturation still carries sleep data; the old value-gate
    # dropped the whole epoch. Any measured vital counts, sentinels do not.
    assert sleep_session.is_sleep_vitals(_epoch_at(1000, hr=52, spo2=85))
    assert sleep_session.is_sleep_vitals(_epoch_at(1000, hrv=40))
    assert not sleep_session.is_sleep_vitals(_epoch_at(1000))  # idle template


def test_sessions_break_at_gaps_not_just_contiguity() -> None:
    # RingLink's unbounded continuity produced a 32-hour "night"; gaps must
    # break sessions even though epochs are individually valid.
    night = [_epoch_at(1000 + i * 300, hr=55) for i in range(10)]
    assert len(sleep_session.group_sessions(night)) == 1
    second = [_epoch_at(4900 + i * 300, hr=55) for i in range(10)]  # 1200 s gap
    assert len(sleep_session.group_sessions(night + second)) == 2


def test_short_runs_are_not_sessions() -> None:
    stray = [_epoch_at(1000 + i * 300, hr=70) for i in range(4)]  # < MIN_SESSION_EPOCHS
    assert sleep_session.group_sessions(stray) == []


def test_summary_reports_window_and_aggregates() -> None:
    session = [_epoch_at(1000 + i * 300, hr=50 + i, spo2=90 + (i % 3)) for i in range(10)]
    summary = sleep_session.summarize(session)
    assert summary["epochs"] == 10
    assert summary["duration_min"] == round((9 * 300 + 150) / 60.0, 1)
    assert summary["avg_heart_rate"] == round(sum(50 + i for i in range(10)) / 10, 1)
    assert summary["min_spo2"] == 90
    assert summary["max_spo2"] == 92


def test_logging_sleep_requires_fresh_duty_cycle_coverage() -> None:
    # #190 witness: SpO2 every 300 s while the program runs (alternate 150 s epochs).
    running = [_epoch_at(9000 + i * 150, hr=55, spo2=95 if i % 2 == 0 else None) for i in range(31)]
    assert sleep_session.observe(running, now_unix=13500)["sleep_in_progress"]
    # Stale: nothing measured for over the window.
    assert not sleep_session.observe(running, now_unix=15750)["sleep_in_progress"]


def test_daytime_wear_does_not_post_as_sleep() -> None:
    # HR-only run (no SpO2 program): worn, but not the ring logging sleep.
    daytime = [_epoch_at(1000 + i * 150, hr=72) for i in range(40)]
    state = sleep_session.observe(daytime, now_unix=1000 + 40 * 150)
    assert not state["sleep_in_progress"]
    assert state["completed_session"] is None


def test_completed_session_posts_once() -> None:
    night = [_epoch_at(1000 + i * 300, hr=55, spo2=95 if i % 2 == 0 else None) for i in range(20)]
    # Run ended: last epoch is older than SESSION_GAP_S ago.
    now = night[-1]["counter"] + protocol.COUNTER_EPOCH + sleep_session.SESSION_GAP_S + 1
    first = sleep_session.observe(night, now_unix=now)
    assert first["completed_session"] is not None
    assert first["completed_session"]["epochs"] == 20
    # Same end posted again -> no duplicate.
    again = sleep_session.observe(
        night, now_unix=now + 600, posted_end=first["completed_session"]["end_unix"]
    )
    assert again["completed_session"] is None