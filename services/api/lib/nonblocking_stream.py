from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import threading
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any


def _build_iterable(
    factory: Callable[..., Iterable[Any]],
    stop_event: threading.Event,
) -> Iterable[Any]:
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory()

    params = signature.parameters.values()
    supports_positional = any(
        param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        )
        for param in params
    )
    if supports_positional:
        return factory(stop_event)

    supports_kw = (
        "stop_event" in signature.parameters
        or any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in signature.parameters.values()
        )
    )
    if supports_kw:
        return factory(stop_event=stop_event)

    return factory()


async def iter_sync_generator_nonblocking(
    factory: Callable[..., Iterable[Any]],
    *,
    thread_name: str = "sync-stream-bridge",
    join_timeout: float = 1.0,
    queue_maxsize: int = 128,
) -> AsyncIterator[Any]:
    """Bridge a sync iterator into async iteration without blocking event loop."""
    if queue_maxsize <= 0:
        raise ValueError("queue_maxsize must be greater than 0")

    loop = asyncio.get_running_loop()
    event_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=queue_maxsize)
    stop_event = threading.Event()

    def enqueue(kind: str, payload: Any = None) -> bool:
        while not stop_event.is_set():
            try:
                future = asyncio.run_coroutine_threadsafe(
                    event_queue.put((kind, payload)),
                    loop,
                )
            except RuntimeError:
                # Loop might already be closed during shutdown.
                return False

            try:
                future.result(timeout=0.1)
                return True
            except concurrent.futures.TimeoutError:
                # Backpressure: wait for queue capacity or cancellation.
                future.cancel()
                continue
            except RuntimeError:
                return False
        return False

    def worker() -> None:
        try:
            iterable = _build_iterable(factory, stop_event)
            for item in iterable:
                if stop_event.is_set():
                    break
                if not enqueue("item", item):
                    break
        except Exception as exc:  # noqa: BLE001
            enqueue("error", exc)
        finally:
            enqueue("done")

    thread = threading.Thread(target=worker, name=thread_name, daemon=True)
    thread.start()

    try:
        while True:
            kind, payload = await event_queue.get()
            if kind == "item":
                yield payload
                continue
            if kind == "error":
                if isinstance(payload, BaseException):
                    raise payload
                raise RuntimeError("sync stream worker failed")
            if kind == "done":
                break
    except asyncio.CancelledError:
        stop_event.set()
        raise
    finally:
        stop_event.set()
        await asyncio.shield(asyncio.to_thread(thread.join, join_timeout))
