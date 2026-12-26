"""Stored nights grow with later syncs and respect the retention option."""

from __future__ import annotations

from conftest import load_module

history = load_module("sleep_history")
DAY = history.DAY_SECONDS


def _night(start: int, end: int, epochs: int) -> dict:
    return {"start_unix": start, "end_unix": end, "epochs": epochs}


def test_growing_night_replaces_its_earlier_version() -> None:
    early = _night(1000, 4000, 20)
    full = _night(1000, 9000, 50)
    assert history.merge([early], [full], 9000, None) == [full]


def test_truncated_recompute_does_not_shrink_a_night() -> None:
    full = _night(1000, 9000, 50)
    assert history.merge([full], [_night(5000, 9000, 25)], 9000, None) == [full]


def test_separate_nights_are_kept_oldest_first() -> None:
    first, second = _night(1000, 2000, 9), _night(DAY, DAY + 2000, 9)
    assert history.merge([second], [first], DAY + 2000, None) == [first, second]


def test_retention_prunes_old_nights_and_forever_keeps_them() -> None:
    old, new = _night(0, 1000, 9), _night(100 * DAY, 100 * DAY + 1000, 9)
    now = 100 * DAY + 2000
    assert history.merge([old, new], [], now, 90) == [new]
    assert history.merge([old, new], [], now, None) == [old, new]
