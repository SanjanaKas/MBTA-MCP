"""A tiny async TTL cache.

Static GTFS data (routes, stations, which routes serve a stop) changes at most a few
times a day, while the public API allows 20 req/min without a key. Caching it keeps
each tool call to roughly one live request (predictions/alerts) after warm-up.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Hashable
from typing import Any, TypeVar

T = TypeVar("T")


class TTLCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._data: dict[Hashable, tuple[float, Any]] = {}
        self._locks: dict[Hashable, asyncio.Lock] = {}

    async def get_or_set(self, key: Hashable, ttl: float, factory: Callable[[], Awaitable[T]]) -> T:
        """Return the cached value for ``key``, or compute it with ``factory``.

        Concurrent callers for the same key share a single in-flight fetch, so a burst
        of parallel tool calls on a cold cache doesn't fan out into duplicate requests.
        Failures are not cached.
        """
        hit = self._lookup(key)
        if hit is not None:
            return hit[0]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._lookup(key)
            if hit is not None:
                return hit[0]
            value = await factory()
            self._data[key] = (self._clock() + ttl, value)
            return value

    def clear(self) -> None:
        self._data.clear()

    def _lookup(self, key: Hashable) -> tuple[Any] | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires, value = entry
        if self._clock() >= expires:
            del self._data[key]
            return None
        return (value,)
