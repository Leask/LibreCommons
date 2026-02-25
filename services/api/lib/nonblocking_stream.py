from __future__ import annotations

import asyncio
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
) -> AsyncIterator[Any]:
    """Bridge a sync iterator into async iteration without blocking event loop."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
    stop_event = threading.Event()

    def enqueue(kind: str, payload: Any = None) -> None:
        def put_item() -> None:
            queue.put_nowait((kind, payload))

        try:
            loop.call_soon_threadsafe(put_item)
        except RuntimeError:
            # Loop might already be closed during shutdown.
            return

    def worker() -> None:
        try:
            iterable = _build_iterable(factory, stop_event)
            for item in iterable:
                if stop_event.is_set():
                    break
                enqueue("item", item)
        except Exception as exc:  # noqa: BLE001
            enqueue("error", exc)
        finally:
            enqueue("done")

    thread = threading.Thread(target=worker, name=thread_name, daemon=True)
    thread.start()

    try:
        while True:
            kind, payload = await queue.get()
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
        await asyncio.to_thread(thread.join, join_timeout)
