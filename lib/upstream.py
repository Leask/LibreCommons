from __future__ import annotations

import asyncio
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterator, Optional

from lib.db import execute, query
from lib.db import table_name
from lib.sql import (
    build_delay_upstream_start_slot_sql,
    build_get_upstream_next_allowed_at_sql,
    build_note_upstream_error_sql,
    build_try_acquire_upstream_start_slot_sql,
    build_upstream_gate_storage_statements,
)


SYS_LOCKS_TABLE = table_name('sys_locks')
DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS = 0.5
FOREGROUND_PRIORITY = 'foreground'
BACKGROUND_PRIORITY = 'background'

_UPSTREAM_PRIORITY: ContextVar[str] = ContextVar(
    'upstream_request_priority',
    default=FOREGROUND_PRIORITY,
)
_PREPARED = False
_PREPARE_LOCK = asyncio.Lock()


class UpstreamBusyError(RuntimeError):
    pass


@dataclass(frozen=True)
class UpstreamGateSpec:
    key: str
    min_interval_seconds: float


def _normalize_interval_seconds(value: Optional[float]) -> float:
    if value is None:
        return DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS
    return max(0.0, float(value))


def current_upstream_priority() -> str:
    return _UPSTREAM_PRIORITY.get()


@contextmanager
def upstream_request_priority(priority: str) -> Iterator[None]:
    token = _UPSTREAM_PRIORITY.set(priority)
    try:
        yield
    finally:
        _UPSTREAM_PRIORITY.reset(token)


def _storage_statements() -> list[str]:
    return build_upstream_gate_storage_statements(
        table_name=SYS_LOCKS_TABLE,
    )


async def ensure_upstream_gate_storage() -> None:
    global _PREPARED
    if _PREPARED:
        return
    async with _PREPARE_LOCK:
        if _PREPARED:
            return
        for sql in _storage_statements():
            await execute(sql)
        _PREPARED = True


async def try_acquire_upstream_start_slot(
    spec: UpstreamGateSpec,
) -> tuple[bool, Optional[datetime]]:
    await ensure_upstream_gate_storage()

    interval_seconds = _normalize_interval_seconds(
        spec.min_interval_seconds,
    )
    rows = await query(
        build_try_acquire_upstream_start_slot_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (
            spec.key,
            interval_seconds,
            interval_seconds,
        ),
        access_mode='primary',
    )
    if rows:
        return True, rows[0]['next_allowed_at']

    rows = await query(
        build_get_upstream_next_allowed_at_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (spec.key,),
        access_mode='primary',
    )
    next_allowed_at = rows[0]['next_allowed_at'] if rows else None
    return False, next_allowed_at


async def note_upstream_error(
    lock_key: str,
    exc: Exception,
) -> None:
    await ensure_upstream_gate_storage()
    message = str(exc).strip()
    if len(message) > 2000:
        message = message[:2000]
    await execute(
        build_note_upstream_error_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (lock_key, message),
        access_mode='primary',
    )


async def delay_upstream_start_slot(
    lock_key: str,
    delay_seconds: float,
    *,
    message: str = '',
) -> None:
    await ensure_upstream_gate_storage()
    message = str(message or '').strip()
    if len(message) > 2000:
        message = message[:2000]
    await execute(
        build_delay_upstream_start_slot_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (
            lock_key,
            _normalize_interval_seconds(delay_seconds),
            message,
        ),
        access_mode='primary',
    )


async def acquire_upstream_start_slot(
    spec: UpstreamGateSpec,
    *,
    priority: Optional[str] = None,
) -> bool:
    normalized_priority = priority or current_upstream_priority()
    while True:
        acquired, next_allowed_at = await try_acquire_upstream_start_slot(spec)
        if acquired:
            return True
        if normalized_priority == BACKGROUND_PRIORITY:
            return False
        wait_seconds = DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS
        if next_allowed_at is not None:
            now = datetime.now(timezone.utc)
            wait_seconds = max(
                0.01,
                (next_allowed_at - now).total_seconds(),
            )
        await asyncio.sleep(wait_seconds)


async def run_upstream_operation(
    spec: UpstreamGateSpec,
    operation: Callable[[], Awaitable[Any] | Any],
    *,
    priority: Optional[str] = None,
) -> Any:
    acquired = await acquire_upstream_start_slot(
        spec,
        priority=priority,
    )
    if not acquired:
        raise UpstreamBusyError(
            f'Upstream gate busy for {spec.key}'
        )

    try:
        result = operation()
        if inspect.isawaitable(result):
            return await result
        return result
    except Exception as exc:
        await note_upstream_error(spec.key, exc)
        raise


__all__ = [
    'BACKGROUND_PRIORITY',
    'DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS',
    'FOREGROUND_PRIORITY',
    'SYS_LOCKS_TABLE',
    'UpstreamBusyError',
    'UpstreamGateSpec',
    'acquire_upstream_start_slot',
    'current_upstream_priority',
    'delay_upstream_start_slot',
    'ensure_upstream_gate_storage',
    'note_upstream_error',
    'run_upstream_operation',
    'try_acquire_upstream_start_slot',
    'upstream_request_priority',
]
