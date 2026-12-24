"""LE bond helper. Walk HA Bleak wrappers the same way the local session pairs."""

from __future__ import annotations

import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)


def iter_ble_clients(client: Any):
    """Yield a Bleak client and nested HA/service-cache backends."""
    seen: set[int] = set()
    current = client
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = getattr(current, "_backend", None) or getattr(current, "_client", None)


async def pair_ble_client(client: Any) -> bool:
    """Call pair() on the first backend that exposes it. Failure is non-fatal."""
    for candidate in iter_ble_clients(client):
        pair = getattr(candidate, "pair", None)
        if not callable(pair):
            continue
        try:
            await pair()
            return True
        except Exception as err:  # noqa: BLE001 - pairing support varies by backend
            _LOGGER.debug("pair skipped or failed: %s", err)
            return False
    return False
