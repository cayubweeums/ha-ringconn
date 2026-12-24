"""HA pairing walks Bleak wrappers and calls pair() on the backend that exposes it."""

from __future__ import annotations

import asyncio

from conftest import load_module

pairing = load_module("pairing")


class InnerClient:
    def __init__(self) -> None:
        self.paired = False
        self.calls: list[str] = []

    async def pair(self) -> None:
        self.calls.append("pair")
        self.paired = True


class HaWrapper:
    """Stand-in for HA BleakClientWithServiceCache wrapping a backend."""

    def __init__(self, backend: InnerClient) -> None:
        self._backend = backend


def test_pair_ble_client_calls_pair_on_plain_client() -> None:
    client = InnerClient()
    asyncio.run(pairing.pair_ble_client(client))
    assert client.paired is True
    assert client.calls == ["pair"]


def test_pair_ble_client_walks_ha_backend_wrapper() -> None:
    inner = InnerClient()
    wrapped = HaWrapper(inner)
    asyncio.run(pairing.pair_ble_client(wrapped))
    assert inner.paired is True


def test_pair_ble_client_noops_when_backend_cannot_pair() -> None:
    class NoPair:
        pass

    asyncio.run(pairing.pair_ble_client(NoPair()))
