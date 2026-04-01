import asyncio
import json
import os
import random
import re
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from typing import Dict, List, Optional, Tuple
from uuid import uuid4


def _env_flag(*names: str, default: str = 'false') -> bool:
    for name in names:
        value = os.getenv(name)
        if value is not None:
            return value.lower() == 'true'
    return default.lower() == 'true'


ENABLE_DB_REPLAY_LOGGING = _env_flag(
    'REPLAY_DB_LOGGING', 'ENABLE_DB_REPLAY_LOGGING'
)

SUB_QUERY_COUNT = 30

_primary_async_pool: Optional[AsyncConnectionPool] = None
_read_async_pools: List[AsyncConnectionPool] = []
_async_pool_labels: Dict[int, str] = {}
_ASYNC_POOL_OPEN_LOCK = asyncio.Lock()

_READ_KEYWORDS = {'SELECT', 'SHOW', 'DESCRIBE'}
_WRITE_KEYWORDS = {
    'INSERT',
    'UPDATE',
    'DELETE',
    'UPSERT',
    'MERGE',
    'CREATE',
    'ALTER',
    'DROP',
    'TRUNCATE',
    'GRANT',
    'REVOKE',
    'COPY',
}
_BM25_PRIMARY_MARKERS = (
    '@@@',
    'paradedb.score(',
)

def escape_bm25_query_simple(q: str) -> str:
    if not isinstance(q, str):
        return q
    return q.replace("'", r"\'")


def _parse_nodes(default_port: Optional[str]) -> List[Tuple[str, str]]:
    nodes_env = os.getenv('POSTGRES_NODES')
    if nodes_env:
        nodes: List[Tuple[str, str]] = []
        for raw_node in nodes_env.split(','):
            raw_node = raw_node.strip()
            if not raw_node:
                continue
            if ':' in raw_node:
                host, port = raw_node.rsplit(':', 1)
            else:
                host, port = raw_node, default_port
            if not host or not port:
                raise EnvironmentError(
                    'Each entry in POSTGRES_NODES must include a host and port '
                    '(host:port) or define POSTGRES_PORT'
                )
            nodes.append((host.strip(), port.strip()))
        if nodes:
            return nodes
    host = os.getenv('POSTGRES_HOST')
    port = os.getenv('POSTGRES_PORT')
    if not host or not port:
        raise EnvironmentError(
            'No PostgreSQL hosts configured. Set POSTGRES_HOST/POSTGRES_PORT '
            'or POSTGRES_NODES.'
        )
    return [(host.strip(), port.strip())]


def _build_conninfo(
    host: str,
    port: str,
    user: str,
    password: str,
    db: str,
) -> str:
    return f'postgresql://{user}:{password}@{host}:{port}/{db}'

async def _ensure_async_pools() -> None:
    global _primary_async_pool, _read_async_pools
    if _primary_async_pool is not None:
        return

    async with _ASYNC_POOL_OPEN_LOCK:
        if _primary_async_pool is not None:
            return

        postgres_user = os.getenv('POSTGRES_USER')
        postgres_password = os.getenv('POSTGRES_PASSWORD')
        postgres_db = os.getenv('POSTGRES_DB')
        postgres_port = os.getenv('POSTGRES_PORT')

        if not all([postgres_user, postgres_password, postgres_db]):
            raise EnvironmentError(
                'One or more required PostgreSQL environment variables are missing.'
            )

        nodes = _parse_nodes(postgres_port)
        pools: List[AsyncConnectionPool] = []
        for index, (host, port) in enumerate(nodes):
            print(
                f'> Connecting async PostgreSQL node {index} at {host}:{port}...',
                flush=True,
            )
            pool = AsyncConnectionPool(
                conninfo=_build_conninfo(
                    host, port, postgres_user, postgres_password, postgres_db
                ),
                kwargs={'autocommit': True},
                min_size=8,
                max_size=64,
                open=False,
            )
            await pool.open()
            pools.append(pool)
            _async_pool_labels[id(pool)] = f'{index} ({host}:{port})'

        _primary_async_pool = pools[0]
        _read_async_pools = pools if len(pools) > 1 else pools[:1]

async def get_pool_async() -> AsyncConnectionPool:
    await _ensure_async_pools()
    assert _primary_async_pool is not None
    return _primary_async_pool


async def init_db() -> None:
    await _ensure_async_pools()

async def clean_db_async() -> None:
    global _primary_async_pool, _read_async_pools
    if _primary_async_pool:
        await _primary_async_pool.close()
    for read_pool in _read_async_pools:
        if read_pool is not _primary_async_pool:
            await read_pool.close()
    _primary_async_pool = None
    _read_async_pools = []
    _async_pool_labels.clear()

async def _get_random_read_pool_async() -> AsyncConnectionPool:
    await _ensure_async_pools()
    assert _read_async_pools, 'Async read pools must be initialised'
    return random.choice(_read_async_pools)


def _is_bm25_query(sql: Optional[str]) -> bool:
    if not sql:
        return False
    sql_normalized = sql.lower()
    return any(marker in sql_normalized for marker in _BM25_PRIMARY_MARKERS)


def _should_force_primary_for_bm25(
    sql: Optional[str],
    access_mode: str,
) -> bool:
    if access_mode == 'primary':
        return True
    return _is_bm25_query(sql)


def _should_use_read_pool(sql: Optional[str], access_mode: str) -> bool:
    if access_mode == 'primary':
        return False
    if access_mode == 'read':
        return True
    if not sql:
        return False
    match = re.match(r'\s*([a-zA-Z]+)', sql)
    if not match:
        return False
    keyword = match.group(1).upper()
    if keyword in _READ_KEYWORDS:
        return True
    if keyword in _WRITE_KEYWORDS:
        return False
    return False

def _render_sql_for_logging_async(sql, values):
    del values
    return sql or ''


def _format_db_params(values):
    if values is None:
        return None
    try:
        return json.dumps(values, default=str, ensure_ascii=False)
    except TypeError:
        try:
            if isinstance(values, (list, tuple)):
                return json.dumps([str(item) for item in values], ensure_ascii=False)
            if isinstance(values, dict):
                return json.dumps(
                    {key: str(val) for key, val in values.items()},
                    ensure_ascii=False,
                )
        except Exception:
            pass
    return str(values)


def _log_db_replay(
    query_id: str,
    compiled_sql: str,
    *,
    role: str,
    node_label: str,
    requested_access: str,
    params_text: Optional[str],
) -> None:
    if not ENABLE_DB_REPLAY_LOGGING:
        return
    print(
        f'\n[REPLAY DB {query_id}] role={role} node={node_label} '
        f'requested_access={requested_access}',
        flush=True,
    )
    if compiled_sql:
        print('psql "$REPLAY_DB_DSN" <<\'SQL\'', flush=True)
        print(compiled_sql, flush=True)
        print('SQL', flush=True)
    if params_text:
        print(f'[REPLAY DB {query_id}] params={params_text}', flush=True)

async def execute_query_async(sql, values=None, *, access_mode: str = 'auto'):
    if _should_force_primary_for_bm25(sql, access_mode):
        pool = await get_pool_async()
    else:
        pool = (
            await _get_random_read_pool_async()
            if _should_use_read_pool(sql, access_mode)
            else await get_pool_async()
        )
    role = 'primary' if pool is _primary_async_pool else 'read'
    node_label = _async_pool_labels.get(id(pool), 'unknown')
    requested_access = access_mode
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            return await query_db_async(
                cur,
                sql,
                values,
                query_meta={
                    'requested_access': requested_access,
                    'role': role,
                    'node_label': node_label,
                },
            )

async def query_db_async(cur, sql=None, values=None, *, query_meta=None, **kwargs):
    query_id = uuid4().hex[:8]
    meta = query_meta or {}
    params_text = _format_db_params(values)
    compiled_sql = _render_sql_for_logging_async(sql, values)
    _log_db_replay(
        query_id,
        compiled_sql,
        role=meta.get('role', 'unknown'),
        node_label=meta.get('node_label', 'unknown'),
        requested_access=meta.get('requested_access', 'auto'),
        params_text=params_text,
    )
    try:
        cursor = await cur.execute(sql, values, **kwargs)
        if cursor.description:
            results = await cursor.fetchall()
            if ENABLE_DB_REPLAY_LOGGING:
                print(f'[REPLAY DB {query_id}] rows={len(results)}', flush=True)
            return list(results)
        if ENABLE_DB_REPLAY_LOGGING:
            rowcount = cursor.rowcount if cursor.rowcount is not None else 'unknown'
            print(f'[REPLAY DB {query_id}] rowcount={rowcount}', flush=True)
        return []
    except Exception as e:
        if ENABLE_DB_REPLAY_LOGGING:
            print(f'[REPLAY DB {query_id}] ERROR: {e}', flush=True)
        raise e

__all__ = [
    'SUB_QUERY_COUNT',
    'get_pool_async',
    'escape_bm25_query_simple',
    'execute_query_async',
    'query_db_async',
    'clean_db_async',
    'init_db',
]
