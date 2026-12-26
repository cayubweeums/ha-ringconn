"""Sleep-session logic: structural classification, gap-bounded sessions, posting."""

from __future__ import annotations

from conftest import load_module

sleep_session = load_module("sleep_session")
protocol = load_module("protocol")


def _epoch_at(unix: int, *, hr=None, hrv=None, spo2=None, rr=None, motion_slots=None) -> dict:
    return {
        "counter": unix - protocol.COUNTER_EPOCH,
        "heart_rate": hr,
        "hrv_rmssd": hrv,
        "confidence": None,
        "respiratory_rate": rr,
        "spo2": spo2,
        "motion_slots": motion_slots,
    }


def test_sessions_break_at_gaps_not_just_contiguity() -> None:
    # RingLink's unbounded continuity produced a 32-hour "night"; gaps must
    # break sessions even though epochs are individually valid.
    night = [_epoch_at(1000 + i * 300, hr=55) for i in range(10)]
    assert len(sleep_session.group_sessions(night)) == 1
    start = 1000 + 9 * 300 + sleep_session.SESSION_GAP_S + 300
    second = [_epoch_at(start + i * 300, hr=55) for i in range(10)]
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
    assert state["sessions"] == []


def test_sporadic_daytime_spo2_is_not_a_night() -> None:
    spot = [_epoch_at(1000 + i * 1500, hr=72, spo2=97) for i in range(30)]
    assert sleep_session.observe(spot, now_unix=100_000)["sessions"] == []


def test_daytime_heart_rate_does_not_stretch_the_night() -> None:
    day = [_epoch_at(1000 + i * 150, hr=75) for i in range(100)]
    start = 1000 + 100 * 150
    night = [
        _epoch_at(start + i * 150, hr=55, spo2=95 if i % 2 == 0 else None)
        for i in range(41)
    ]
    [session] = sleep_session.observe(day + night, now_unix=start + 9000)["sessions"]
    assert session["start_unix"] == start
    assert session["epochs"] == 41
    total = session["asleep_min"] + session["awake_min"]
    assert round(total, 1) == session["duration_min"]


def test_summary_respiratory_rate_is_median_over_asleep_epochs(monkeypatch) -> None:
    epochs = [
        _epoch_at(1000 + i * 300, hr=55, spo2=96, rr=rr)
        for i, rr in enumerate([99.0, 12.0, 14.0, 16.0, 20.0])
    ]
    # The first epoch is staged awake: its rate must not pull the median.
    monkeypatch.setattr(
        sleep_session, "classify", lambda _eps: ["awake", "light", "deep", "rem", "light"]
    )
    summary = sleep_session.summarize(epochs)
    assert summary["respiratory_rate"] == 15.0


def test_summary_respiratory_rate_is_none_without_any_measurement(monkeypatch) -> None:
    epochs = [_epoch_at(1000 + i * 300, hr=55, spo2=96) for i in range(5)]
    monkeypatch.setattr(sleep_session, "classify", lambda _eps: ["light"] * 5)
    summary = sleep_session.summarize(epochs)
    assert summary["respiratory_rate"] is None
