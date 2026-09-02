from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import threading
from typing import ParamSpec, TypeVar
from weakref import WeakKeyDictionary


P = ParamSpec('P')
T = TypeVar('T')


class OrderedAsyncExecutor:
    """Run blocking work off-loop while preserving submission order.

    Each instance owns one worker thread. Callers on the same event loop wait
    on a fair ``asyncio.Lock`` before submitting work, so large payloads do not
    accumulate in the executor's unbounded internal queue. Waiting callers
    yield normally and therefore do not block unrelated async work.

    Locks are kept per event loop so the helper remains safe in tests and in
    processes that create more than one loop over their lifetime.
    """

    def __init__(self, name: str) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=name,
        )
        self._locks: WeakKeyDictionary[
            asyncio.AbstractEventLoop,
            asyncio.Lock,
        ] = WeakKeyDictionary()
        self._locks_guard = threading.Lock()

    def _lock_for_loop(
        self,
        loop: asyncio.AbstractEventLoop,
    ) -> asyncio.Lock:
        with self._locks_guard:
            lock = self._locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[loop] = lock
            return lock

    async def run(
        self,
        function: Callable[P, T],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> T:
        loop = asyncio.get_running_loop()
        lock = self._lock_for_loop(loop)
        call = partial(function, *args, **kwargs)
        async with lock:
            return await loop.run_in_executor(self._executor, call)


__all__ = ['OrderedAsyncExecutor']
