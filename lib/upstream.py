from __future__ import annotations

import asyncio
import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterator, Optional

from lib.db import execute, query
from lib.schema import table_name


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
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {SYS_LOCKS_TABLE} (
            lock_key TEXT PRIMARY KEY,
            next_allowed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_acquired_at TIMESTAMPTZ NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_error_at TIMESTAMPTZ NULL,
            last_error_message TEXT NULL
        )
        """,
    ]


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
        f"""
        INSERT INTO {SYS_LOCKS_TABLE} AS locks (
            lock_key,
            next_allowed_at,
            last_acquired_at,
            updated_at
        )
        VALUES (
            %s,
            CURRENT_TIMESTAMP + (%s * interval '1 second'),
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP
        )
        ON CONFLICT (lock_key) DO UPDATE
        SET next_allowed_at = CURRENT_TIMESTAMP
            + (%s * interval '1 second'),
            last_acquired_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE locks.next_allowed_at <= CURRENT_TIMESTAMP
        RETURNING next_allowed_at
        """,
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
        f"""
        SELECT next_allowed_at
        FROM {SYS_LOCKS_TABLE}
        WHERE lock_key = %s
        """,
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
        f"""
        INSERT INTO {SYS_LOCKS_TABLE} (
            lock_key,
            updated_at,
            last_error_at,
            last_error_message
        )
        VALUES (
            %s,
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP,
            %s
        )
        ON CONFLICT (lock_key) DO UPDATE
        SET updated_at = CURRENT_TIMESTAMP,
            last_error_at = CURRENT_TIMESTAMP,
            last_error_message = EXCLUDED.last_error_message
        """,
        (lock_key, message),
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
    'ensure_upstream_gate_storage',
    'note_upstream_error',
    'run_upstream_operation',
    'try_acquire_upstream_start_slot',
    'upstream_request_priority',
]
