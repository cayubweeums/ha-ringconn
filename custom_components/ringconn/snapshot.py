"""Coordinator failure snapshot. First poll must not raise."""

from __future__ import annotations

from typing import Any


def failure_snapshot(
    prior: dict[str, Any] | None,
    err: BaseException,
    *,
    debug: bool,
) -> dict[str, Any]:
    data = dict(prior or {})
    data["debug_sync_ok"] = False
    data["last_error"] = str(err)
    if debug:
        data["debug_last_error"] = str(err)
    return data
