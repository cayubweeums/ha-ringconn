"""Append-only record of what the ring and the Bluetooth link did. No HA imports.

One JSON object per line, one file per day, so days of data can be collected and
read back later (tools/analyze_log.py). Unlike the rolling debug log it is never
rewritten. Does nothing unless debug mode is on.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)
RETENTION_DAYS = 30
MAX_TOTAL_BYTES = 200_000_000
# A stuck disk must not grow memory without bound.
MAX_PENDING = 20_000


class EventLog:
    def __init__(self, directory: str | Path, prefix: str, *, enabled: bool) -> None:
        self.enabled = enabled
        self.directory = Path(directory)
        self.prefix = prefix
        self._pending: list[tuple[str, str]] = []

    def emit(self, kind: str, **fields: Any) -> None:
        """Queue one event. Cheap enough to call from a Bluetooth callback."""
        if not self.enabled:
            return
        now = time.time()
        row = {"ts": round(now, 3), "kind": kind, **fields}
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        self._pending.append((day, json.dumps(row, default=str, separators=(",", ":"))))
        del self._pending[:-MAX_PENDING]

    def take(self) -> list[tuple[str, str]]:
        """Hand over what is queued, so it can be written off the event loop."""
        pending, self._pending = self._pending, []
        return pending

    def write(self, pending: list[tuple[str, str]]) -> None:
        """Blocking. Append the lines; prune whenever a new file starts."""
        if not pending:
            return
        by_day: dict[str, list[str]] = {}
        for day, line in pending:
            by_day.setdefault(day, []).append(line)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            for day, lines in by_day.items():
                path = self.directory / f"{self.prefix}-{day}.jsonl"
                new = not path.exists()
                with path.open("a", encoding="utf-8") as out:
                    out.write("\n".join(lines) + "\n")
                if new:
                    self.prune()
        except OSError as err:
            _LOGGER.warning("could not write the RingConn event log: %s", err)

    def prune(self, now: float | None = None) -> None:
        """Blocking. Drop files past the retention window or over the size cap."""
        files = sorted(self.directory.glob(f"{self.prefix}-*.jsonl"))
        cutoff = datetime.fromtimestamp(
            (now or time.time()) - RETENTION_DAYS * 86400, timezone.utc
        ).strftime("%Y-%m-%d")
        total = sum(path.stat().st_size for path in files)
        # Oldest first; never the newest file.
        for path in files[:-1]:
            if path.stem.removeprefix(f"{self.prefix}-") >= cutoff and total <= MAX_TOTAL_BYTES:
                break
            total -= path.stat().st_size
            path.unlink(missing_ok=True)
