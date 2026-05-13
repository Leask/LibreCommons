from __future__ import annotations

import asyncio
import ipaddress
import inspect
import logging
import os
import socket
import time
import urllib.request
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
DEFAULT_EGRESS_IP_URL = 'https://ifconfig.me/ip'
DEFAULT_EGRESS_SCOPED_LOCK_KEYS = frozenset({
    'arxiv_api',
    'arxiv_html',
    'arxiv_oai',
    'arxiv_pdf',
    'europe_pmc',
    'ncbi_eutils',
    'oai',
    'pmc_idconv',
})
DEFAULT_VERBOSE_GATE_LOG_KEYS = frozenset({'pmc_oai'})
FOREGROUND_PRIORITY = 'foreground'
BACKGROUND_PRIORITY = 'background'

logger = logging.getLogger(__name__)
_UPSTREAM_PRIORITY: ContextVar[str] = ContextVar(
    'upstream_request_priority',
    default=FOREGROUND_PRIORITY,
)
_PREPARED = False
_PREPARE_LOCK = asyncio.Lock()
_EGRESS_INITIALIZED = False
_EGRESS_IDENTITY: Optional[str] = None
_EGRESS_INIT_LOCK = asyncio.Lock()
_OWNER_ID: Optional[str] = None


class UpstreamBusyError(RuntimeError):
    pass


@dataclass(frozen=True)
class UpstreamGateSpec:
    key: str
    min_interval_seconds: float
    egress_scoped: Optional[bool] = None


def _normalize_interval_seconds(value: Optional[float]) -> float:
    if value is None:
        return DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS
    return max(0.0, float(value))


def _upstream_egress_scope() -> str:
    value = (os.getenv('UPSTREAM_LIMIT_SCOPE') or 'egress_ip').strip().lower()
    if value in {'global', 'none', 'off', 'false'}:
        return 'global'
    if value in {'egress', 'egress_ip', 'ip', 'auto'}:
        return 'egress_ip'
    if value in {'static', 'manual'}:
        return 'static'
    raise ValueError(
        'UPSTREAM_LIMIT_SCOPE must be global, egress_ip, or static.'
    )


def _split_env_csv(value: str) -> list[str]:
    return [
        item.strip()
        for item in value.split(',')
        if item.strip()
    ]


def _egress_scoped_lock_keys() -> frozenset[str]:
    value = os.getenv('UPSTREAM_EGRESS_SCOPED_KEYS')
    if value is None:
        return DEFAULT_EGRESS_SCOPED_LOCK_KEYS
    return frozenset(_split_env_csv(value))


def _egress_ip_urls() -> list[str]:
    value = os.getenv('UPSTREAM_EGRESS_IP_URLS')
    if value is None:
        value = os.getenv('UPSTREAM_EGRESS_IP_URL', DEFAULT_EGRESS_IP_URL)
    return _split_env_csv(value) or [DEFAULT_EGRESS_IP_URL]


def _verbose_gate_log_keys() -> frozenset[str]:
    value = os.getenv('UPSTREAM_VERBOSE_GATE_LOG_KEYS')
    if value is None:
        return DEFAULT_VERBOSE_GATE_LOG_KEYS
    return frozenset(_split_env_csv(value))


def _should_log_gate(lock_key: str) -> bool:
    keys = _verbose_gate_log_keys()
    return '*' in keys or lock_key in keys


def _upstream_owner_id() -> str:
    global _OWNER_ID
    if _OWNER_ID is not None:
        return _OWNER_ID

    configured = (os.getenv('UPSTREAM_OWNER_ID') or '').strip()
    if configured:
        _OWNER_ID = configured
        return _OWNER_ID

    hostname = (
        os.getenv('HOSTNAME')
        or os.getenv('TAILSCALE_HOSTNAME')
        or socket.gethostname()
        or 'unknown-host'
    )
    parts = [
        f'host={hostname}',
        f'pid={os.getpid()}',
    ]
    if _EGRESS_IDENTITY:
        parts.append(f'egress={_EGRESS_IDENTITY}')
    _OWNER_ID = ';'.join(parts)
    return _OWNER_ID


def upstream_process_label(prefix: str) -> str:
    """Build a compact process label for DB application_name.

    PostgreSQL application_name is intentionally short and visible in
    pg_stat_activity, so keep the detailed owner string in sys_locks and use a
    compact egress-or-host label here.
    """
    hostname = (
        os.getenv('HOSTNAME')
        or os.getenv('TAILSCALE_HOSTNAME')
        or socket.gethostname()
        or 'unknown-host'
    )
    identity = _EGRESS_IDENTITY or hostname
    return f'{prefix}@{identity}#{os.getpid()}'


def _egress_resolve_timeout_seconds() -> float:
    raw = os.getenv('UPSTREAM_EGRESS_RESOLVE_TIMEOUT_SECONDS', '5')
    return max(0.5, float(raw))


def _fetch_egress_ip(url: str, timeout: float) -> str:
    request = urllib.request.Request(
        url,
        headers={'User-Agent': 'II-Commons-Upstream-Gate/1.0'},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode('utf-8').strip()


async def _resolve_reflected_egress_ip() -> str:
    errors = []
    timeout = _egress_resolve_timeout_seconds()
    for url in _egress_ip_urls():
        try:
            value = await asyncio.to_thread(_fetch_egress_ip, url, timeout)
            value = value.splitlines()[0].strip()
            if value:
                return str(ipaddress.ip_address(value))
        except Exception as exc:
            errors.append(f'{url}: {exc}')
    raise RuntimeError(
        'Failed to resolve upstream egress IP. '
        f'Attempts: {"; ".join(errors)}'
    )


async def initialize_upstream_egress_identity() -> Optional[str]:
    """Resolve and cache the upstream egress identity once at startup.

    Public-IP-limited upstreams use per-egress lock keys by default. This
    function intentionally fails fast when the configured scope requires an
    identity and it cannot be resolved.
    """
    global _EGRESS_IDENTITY, _EGRESS_INITIALIZED
    if _EGRESS_INITIALIZED:
        return _EGRESS_IDENTITY

    async with _EGRESS_INIT_LOCK:
        if _EGRESS_INITIALIZED:
            return _EGRESS_IDENTITY

        scope = _upstream_egress_scope()
        explicit = (os.getenv('UPSTREAM_EGRESS_ID') or '').strip()
        if scope == 'global':
            _EGRESS_IDENTITY = None
        elif explicit:
            _EGRESS_IDENTITY = explicit
        elif scope == 'static':
            raise RuntimeError(
                'UPSTREAM_EGRESS_ID is required when '
                'UPSTREAM_LIMIT_SCOPE=static.'
            )
        else:
            _EGRESS_IDENTITY = await _resolve_reflected_egress_ip()

        _EGRESS_INITIALIZED = True
        if _EGRESS_IDENTITY:
            logger.info(
                'Upstream gate egress identity initialized: %s',
                _EGRESS_IDENTITY,
            )
        else:
            logger.info('Upstream gate egress identity disabled.')
        return _EGRESS_IDENTITY


def _should_scope_lock_key(
    lock_key: str,
    egress_scoped: Optional[bool],
) -> bool:
    if '@egress:' in lock_key:
        return False
    if egress_scoped is not None:
        return egress_scoped
    return lock_key in _egress_scoped_lock_keys()


def _effective_lock_key(
    lock_key: str,
    *,
    egress_scoped: Optional[bool] = None,
) -> str:
    if _upstream_egress_scope() == 'global':
        return lock_key
    if not _should_scope_lock_key(lock_key, egress_scoped):
        return lock_key
    if not _EGRESS_INITIALIZED:
        raise RuntimeError(
            'Upstream egress identity has not been initialized.'
        )
    if not _EGRESS_IDENTITY:
        raise RuntimeError(
            'Upstream egress identity is required for scoped lock key '
            f'{lock_key}.'
        )
    return f'{lock_key}@egress:{_EGRESS_IDENTITY}'


def _reset_upstream_egress_identity_for_tests() -> None:
    global _EGRESS_IDENTITY, _EGRESS_INITIALIZED, _OWNER_ID
    _EGRESS_IDENTITY = None
    _EGRESS_INITIALIZED = False
    _OWNER_ID = None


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
    await initialize_upstream_egress_identity()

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
    lock_key = _effective_lock_key(
        spec.key,
        egress_scoped=spec.egress_scoped,
    )
    rows = await query(
        build_try_acquire_upstream_start_slot_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (
            lock_key,
            interval_seconds,
            _upstream_owner_id(),
            interval_seconds,
        ),
        access_mode='primary',
    )
    if rows:
        if _should_log_gate(spec.key):
            logger.info(
                'Upstream gate acquired key=%s effective_key=%s '
                'min_interval=%.3fs next_allowed_at=%s owner=%s',
                spec.key,
                lock_key,
                interval_seconds,
                rows[0]['next_allowed_at'],
                _upstream_owner_id(),
            )
        return True, rows[0]['next_allowed_at']

    rows = await query(
        build_get_upstream_next_allowed_at_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (lock_key,),
        access_mode='primary',
    )
    next_allowed_at = rows[0]['next_allowed_at'] if rows else None
    return False, next_allowed_at


async def note_upstream_error(
    lock_key: str,
    exc: Exception,
    *,
    egress_scoped: Optional[bool] = None,
) -> None:
    await ensure_upstream_gate_storage()
    effective_lock_key = _effective_lock_key(
        lock_key,
        egress_scoped=egress_scoped,
    )
    message = str(exc).strip()
    if len(message) > 2000:
        message = message[:2000]
    await execute(
        build_note_upstream_error_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (
            effective_lock_key,
            message,
            _upstream_owner_id(),
        ),
        access_mode='primary',
    )


async def delay_upstream_start_slot(
    lock_key: str,
    delay_seconds: float,
    *,
    message: str = '',
    egress_scoped: Optional[bool] = None,
) -> None:
    await ensure_upstream_gate_storage()
    effective_lock_key = _effective_lock_key(
        lock_key,
        egress_scoped=egress_scoped,
    )
    message = str(message or '').strip()
    if len(message) > 2000:
        message = message[:2000]
    await execute(
        build_delay_upstream_start_slot_sql(
            table_name=SYS_LOCKS_TABLE,
        ),
        (
            effective_lock_key,
            _normalize_interval_seconds(delay_seconds),
            message,
            _upstream_owner_id(),
        ),
        access_mode='primary',
    )


async def acquire_upstream_start_slot(
    spec: UpstreamGateSpec,
    *,
    priority: Optional[str] = None,
) -> bool:
    normalized_priority = priority or current_upstream_priority()
    started_at = time.perf_counter()
    while True:
        acquired, next_allowed_at = await try_acquire_upstream_start_slot(spec)
        if acquired:
            if _should_log_gate(spec.key):
                logger.info(
                    'Upstream gate ready key=%s priority=%s waited_ms=%d',
                    spec.key,
                    normalized_priority,
                    int((time.perf_counter() - started_at) * 1000),
                )
            return True
        if normalized_priority == BACKGROUND_PRIORITY:
            if _should_log_gate(spec.key):
                logger.info(
                    'Upstream gate deferred key=%s priority=%s '
                    'next_allowed_at=%s',
                    spec.key,
                    normalized_priority,
                    next_allowed_at,
                )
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
        await note_upstream_error(
            spec.key,
            exc,
            egress_scoped=spec.egress_scoped,
        )
        raise


__all__ = [
    'BACKGROUND_PRIORITY',
    'DEFAULT_UPSTREAM_MIN_INTERVAL_SECONDS',
    'DEFAULT_EGRESS_IP_URL',
    'DEFAULT_EGRESS_SCOPED_LOCK_KEYS',
    'FOREGROUND_PRIORITY',
    'SYS_LOCKS_TABLE',
    'UpstreamBusyError',
    'UpstreamGateSpec',
    'acquire_upstream_start_slot',
    'current_upstream_priority',
    'delay_upstream_start_slot',
    'ensure_upstream_gate_storage',
    'initialize_upstream_egress_identity',
    'note_upstream_error',
    'run_upstream_operation',
    'try_acquire_upstream_start_slot',
    'upstream_request_priority',
]
