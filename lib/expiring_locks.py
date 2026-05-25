from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class _LockEntry:
    lock: asyncio.Lock
    last_used_at: float


class AsyncExpiringLockMap:
    """Async keyed lock registry with stale-key pruning.

    The locks are process-local coordination helpers. They are useful for
    deduplicating expensive per-document work, but the key space can grow with
    crawler traffic. Expire unlocked entries after a quiet period so the map
    cannot retain every document id seen by the process.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._guard = asyncio.Lock()
        self._entries: dict[str, _LockEntry] = {}

    async def get(self, key: str) -> asyncio.Lock:
        now = self._clock()
        async with self._guard:
            self._prune_expired(now)
            entry = self._entries.get(key)
            if entry is None:
                entry = _LockEntry(asyncio.Lock(), now)
                self._entries[key] = entry
            else:
                entry.last_used_at = now
            return entry.lock

    async def size(self) -> int:
        async with self._guard:
            self._prune_expired(self._clock())
            return len(self._entries)

    def _prune_expired(self, now: float) -> None:
        expired_keys = [
            key
            for key, entry in self._entries.items()
            if not entry.lock.locked()
            and now - entry.last_used_at > self._ttl_seconds
        ]
        for key in expired_keys:
            del self._entries[key]
