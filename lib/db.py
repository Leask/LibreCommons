import asyncio
import datetime
import json
import os
import random
import re
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import uuid4

from psycopg import OperationalError
from psycopg import errors as psycopg_errors
from psycopg.rows import dict_row
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from lib import logger
from lib.env import GlobalConfig, load_root_env


load_root_env()


def _env_flag(*names: str, default: str = 'false') -> bool:
    for name in names:
        value = os.getenv(name)
        if value is not None:
            return value.lower() == 'true'
    return default.lower() == 'true'


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return int(value)


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return float(value)


def _env_list(name: str, default: Sequence[str]) -> list[str]:
    value = os.getenv(name)
    if value is None or not value.strip():
        return list(default)
    return [item.strip() for item in value.split(',') if item.strip()]


DEBUG = _env_flag('DEBUG')
ENABLE_DB_REPLAY_LOGGING = _env_flag(
    'REPLAY_DB_LOGGING',
    'ENABLE_DB_REPLAY_LOGGING',
)
SUB_QUERY_COUNT = 30

_primary_pool: Optional[AsyncConnectionPool] = None
_read_pools: List[AsyncConnectionPool] = []
_pool_labels: Dict[int, str] = {}
_ASYNC_POOL_OPEN_LOCK = asyncio.Lock()
_pool_runtime_config: Dict[str, Any] = {}

_extensions_ensured = False
_EXTENSION_LOCK = asyncio.Lock()
_vector_prewarm_done = False
_vector_prewarm_refresh_task: Optional[asyncio.Task] = None
_VECTOR_PREWARM_LOCK = asyncio.Lock()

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
_WRITE_KEYWORD_RE = re.compile(
    r'\b(?:'
    + '|'.join(sorted(re.escape(keyword) for keyword in _WRITE_KEYWORDS))
    + r')\b',
    re.IGNORECASE,
)
DEFAULT_BM25_CANDIDATE_MULTIPLIER = int(
    os.getenv('BM25_CANDIDATE_MULTIPLIER', '5')
)
SCHEMA = 'commons'
DEFAULT_VECTOR_PREWARM_INDEXES = (
    f'{SCHEMA}.data_pubmed__vector__vchord_idx',
    f'{SCHEMA}.data_github_doc__vector__vchord_idx',
    f'{SCHEMA}.data_policy_ca_chunks__vector__vchord_idx',
    f'{SCHEMA}.data_arxiv__vector__vchord_idx',
    f'{SCHEMA}.data_policy_wa_chunks__vector__vchord_idx',
    f'{SCHEMA}.data_policy_tx_chunks__vector__vchord_idx',
    f'{SCHEMA}.sys_chunks__vector__vchord_idx',
)
VECTOR_PREWARM_LOCK_KEY = 'commons_vector_prewarm'
DB_RETRY_ATTEMPTS = max(0, _env_int('POSTGRES_RETRY_ATTEMPTS', 2))
_RETRIABLE_DB_ERROR_TEXT = (
    'terminating connection due to administrator command',
    'server closed the connection unexpectedly',
    'connection is closed',
    'connection is lost',
    'consuming input failed',
    'the connection is closed',
)

_JSONB_FIELDS = {
    'article_ids',
    'article_ids_flat',
    'chemicals',
    'exif',
    'funders_json',
    'mesh_headings',
    'meta',
    'permissions_extras',
    'publication_types',
    'self_uris_json',
    'source',
    'stored_files_json',
    'subjects',
    'supplementary_json',
    'tags',
}


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


def schema_name(name: str) -> str:
    return f'{SCHEMA}.{name}'


def table_name(name: str) -> str:
    return schema_name(name)


def index_name(name: str) -> str:
    return schema_name(name)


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
                    'Each entry in POSTGRES_NODES must include a host and '
                    'port (host:port) or define POSTGRES_PORT'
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


def _default_application_name() -> str:
    explicit = os.getenv('POSTGRES_APPLICATION_NAME')
    if explicit:
        return f'{explicit}@{os.getpid()}'

    argv0 = os.path.basename(sys.argv[0] or '').strip()
    stem, _ = os.path.splitext(argv0)
    if stem == '__main__':
        parent = os.path.basename(os.path.dirname(sys.argv[0] or ''))
        stem = parent or 'python'
    if not stem or stem in {'-c', '-'}:
        stem = 'python'
    return f'{stem}@{os.getpid()}'


def _build_conninfo(
    host: str,
    port: str,
    user: str,
    password: str,
    db: str,
    application_name: str,
) -> str:
    return make_conninfo(
        '',
        host=host,
        port=port,
        user=user,
        password=password,
        dbname=db,
        application_name=application_name,
    )


def configure_db_pool(
    *,
    min_size: Optional[int] = None,
    max_size: Optional[int] = None,
    primary_only: Optional[bool] = None,
    application_name: Optional[str] = None,
) -> None:
    if _primary_pool is not None:
        raise RuntimeError(
            'Cannot reconfigure PostgreSQL pools after initialization.'
        )
    if min_size is not None:
        _pool_runtime_config['min_size'] = int(min_size)
    if max_size is not None:
        _pool_runtime_config['max_size'] = int(max_size)
    if primary_only is not None:
        _pool_runtime_config['primary_only'] = bool(primary_only)
    if application_name:
        _pool_runtime_config['application_name'] = application_name


async def _ensure_pools() -> None:
    global _primary_pool, _read_pools
    if _primary_pool is not None:
        return

    async with _ASYNC_POOL_OPEN_LOCK:
        if _primary_pool is not None:
            return

        postgres_user = os.getenv('POSTGRES_USER')
        postgres_password = os.getenv('POSTGRES_PASSWORD')
        postgres_db = os.getenv('POSTGRES_DB')
        postgres_port = os.getenv('POSTGRES_PORT')

        if not all([postgres_user, postgres_password, postgres_db]):
            raise EnvironmentError(
                'One or more required PostgreSQL environment variables are '
                'missing.'
            )

        min_size = max(
            1,
            int(
                _pool_runtime_config.get(
                    'min_size',
                    _env_int('POSTGRES_POOL_MIN_SIZE', 1),
                )
            ),
        )
        max_size = max(
            min_size,
            int(
                _pool_runtime_config.get(
                    'max_size',
                    _env_int('POSTGRES_POOL_MAX_SIZE', 32),
                )
            ),
        )
        pool_timeout = max(1.0, _env_float('POSTGRES_POOL_TIMEOUT', 30.0))
        primary_only = bool(_pool_runtime_config.get('primary_only', False))
        application_name = _pool_runtime_config.get(
            'application_name',
            _default_application_name(),
        )
        nodes = _parse_nodes(postgres_port)
        if primary_only and nodes:
            nodes = nodes[:1]
        pools: List[AsyncConnectionPool] = []
        for index, (host, port) in enumerate(nodes):
            print(f'> Connecting PostgreSQL node {index} at {host}:{port}...', flush=True)
            pool = AsyncConnectionPool(
                conninfo=_build_conninfo(
                    host,
                    port,
                    postgres_user,
                    postgres_password,
                    postgres_db,
                    application_name,
                ),
                kwargs={'autocommit': True},
                min_size=min_size,
                max_size=max_size,
                timeout=pool_timeout,
                open=False,
            )
            await pool.open()
            pools.append(pool)
            _pool_labels[id(pool)] = f'{index} ({host}:{port})'

        _primary_pool = pools[0]
        _read_pools = pools if len(pools) > 1 else pools[:1]


async def get_pool() -> AsyncConnectionPool:
    await _ensure_pools()
    assert _primary_pool is not None
    return _primary_pool


async def init_db(
    *,
    min_size: Optional[int] = None,
    max_size: Optional[int] = None,
    primary_only: Optional[bool] = None,
    application_name: Optional[str] = None,
) -> None:
    configure_db_pool(
        min_size=min_size,
        max_size=max_size,
        primary_only=primary_only,
        application_name=application_name,
    )
    await _ensure_pools()


async def clean_db() -> None:
    global _primary_pool, _read_pools, _vector_prewarm_done

    pools = []
    if _primary_pool:
        pools.append(_primary_pool)
    pools.extend(
        read_pool
        for read_pool in _read_pools
        if read_pool is not _primary_pool
    )

    _primary_pool = None
    _read_pools = []
    _vector_prewarm_done = False
    _pool_labels.clear()

    for pool in pools:
        try:
            await pool.close()
        except (RuntimeError, ValueError) as exc:
            logger.warning('Failed to close PostgreSQL pool cleanly: %s', exc)


async def _get_random_read_pool() -> AsyncConnectionPool:
    await _ensure_pools()
    assert _read_pools, 'Read pools must be initialised'
    return random.choice(_read_pools)


def _is_read_query(sql: Optional[str]) -> bool:
    if not sql:
        return False
    match = re.match(r'\s*([a-zA-Z]+)', sql)
    if not match:
        return False
    keyword = match.group(1).upper()
    if keyword in _READ_KEYWORDS:
        return True
    if keyword == 'WITH':
        return 'SELECT' in sql.upper() and _WRITE_KEYWORD_RE.search(sql) is None
    if keyword in _WRITE_KEYWORDS:
        return False
    return False


def _should_use_read_pool(sql: Optional[str], access_mode: str) -> bool:
    if access_mode == 'read':
        return True
    if access_mode == 'primary':
        return False
    return _is_read_query(sql)


def _is_retriable_db_connection_error(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            psycopg_errors.AdminShutdown,
            psycopg_errors.CrashShutdown,
            psycopg_errors.CannotConnectNow,
        ),
    ):
        return True

    message = str(exc).lower()
    if isinstance(exc, OperationalError):
        return any(text in message for text in _RETRIABLE_DB_ERROR_TEXT)
    return any(text in message for text in _RETRIABLE_DB_ERROR_TEXT)


async def _background_vector_prewarm_refresh(reason: str) -> None:
    global _vector_prewarm_refresh_task
    try:
        logger.info('Refreshing vector index prewarm after %s.', reason)
        await prewarm_vector_indexes()
    except Exception as exc:
        logger.warning(
            'Vector index prewarm refresh failed after %s: %s',
            reason,
            exc,
            exc_info=True,
        )
    finally:
        _vector_prewarm_refresh_task = None


def _schedule_vector_prewarm_refresh(reason: str) -> None:
    global _vector_prewarm_done, _vector_prewarm_refresh_task
    _vector_prewarm_done = False

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if (
        _vector_prewarm_refresh_task is not None
        and not _vector_prewarm_refresh_task.done()
    ):
        return

    _vector_prewarm_refresh_task = loop.create_task(
        _background_vector_prewarm_refresh(reason)
    )


def _render_sql_for_logging(sql, values):
    del values
    return sql or ''


def normalize_keywords(keywords: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        if not isinstance(keyword, str):
            continue
        text = keyword.strip()
        if not text:
            continue
        if text not in seen:
            seen.add(text)
            normalized.append(text)
    return normalized


def escape_query_term(term: str) -> str:
    if not isinstance(term, str):
        return str(term)
    return term.replace('\\', '\\\\').replace('"', '\\"')


def build_phrase_query(term: str) -> str:
    escaped = escape_query_term(' '.join((term or '').split()))
    if not escaped:
        return ''
    return escaped


def build_keyword_query(
    keywords: Sequence[str],
    *,
    base_weight: float,
) -> str:
    del base_weight
    phrases = [
        build_phrase_query(keyword)
        for keyword in normalize_keywords(keywords)
    ]
    phrases = [phrase for phrase in phrases if phrase]
    return ' OR '.join(phrases)


def build_multi_field_query(
    keywords: Sequence[str],
    field_weights: Mapping[str, float],
) -> str:
    del field_weights
    return build_keyword_query(keywords, base_weight=1.0)


def bm25_candidate_k(final_k: int, *, multiplier: int | None = None) -> int:
    target = max(int(final_k or 0), 1)
    factor = multiplier or DEFAULT_BM25_CANDIDATE_MULTIPLIER
    return max(target, target * factor)


def _format_db_params(values):
    if values is None:
        return None
    try:
        return json.dumps(values, default=str, ensure_ascii=False)
    except TypeError:
        try:
            if isinstance(values, (list, tuple)):
                return json.dumps(
                    [str(item) for item in values],
                    ensure_ascii=False,
                )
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


async def query_db(cur, sql=None, values=None, *, query_meta=None, **kwargs):
    query_id = uuid4().hex[:8]
    meta = query_meta or {}
    params_text = _format_db_params(values)
    compiled_sql = _render_sql_for_logging(sql, values)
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
            rowcount = (
                cursor.rowcount if cursor.rowcount is not None else 'unknown'
            )
            print(f'[REPLAY DB {query_id}] rowcount={rowcount}', flush=True)
        return []
    except Exception as exc:
        if ENABLE_DB_REPLAY_LOGGING:
            print(f'[REPLAY DB {query_id}] ERROR: {exc}', flush=True)
        raise


def _log_pool_timeout(
    pool: AsyncConnectionPool,
    *,
    role: str,
    node_label: str,
    access_mode: str,
    sql: Optional[str],
) -> None:
    stats = getattr(pool, 'get_stats', lambda: {})()
    sql_preview = ' '.join(str(sql or '').split())[:220]
    logger.error(
        'PostgreSQL pool timeout role=%s node=%s requested_access=%s '
        'stats=%s sql=%s',
        role,
        node_label,
        access_mode,
        stats,
        sql_preview,
    )


async def execute_query(sql, values=None, *, access_mode: str = 'auto'):
    use_read_pool = _should_use_read_pool(sql, access_mode)
    max_attempts = 1 + (DB_RETRY_ATTEMPTS if use_read_pool else 0)
    for attempt in range(max_attempts):
        pool = (
            await _get_random_read_pool()
            if use_read_pool
            else await get_pool()
        )
        role = 'primary' if pool is _primary_pool else 'read'
        node_label = _pool_labels.get(id(pool), 'unknown')
        try:
            async with pool.connection() as conn:
                async with conn.cursor(row_factory=dict_row) as cur:
                    return await query_db(
                        cur,
                        sql,
                        values,
                        query_meta={
                            'requested_access': access_mode,
                            'role': role,
                            'node_label': node_label,
                        },
                    )
        except PoolTimeout:
            _log_pool_timeout(
                pool,
                role=role,
                node_label=node_label,
                access_mode=access_mode,
                sql=sql,
            )
            raise
        except Exception as exc:
            if _is_retriable_db_connection_error(exc):
                _schedule_vector_prewarm_refresh(
                    f'database reconnect on {node_label}'
                )
                if attempt + 1 < max_attempts:
                    logger.warning(
                        'PostgreSQL connection error role=%s node=%s '
                        'requested_access=%s attempt=%s/%s; retrying read '
                        'query: %s',
                        role,
                        node_label,
                        access_mode,
                        attempt + 1,
                        max_attempts,
                        exc,
                    )
                    continue
            raise

    raise RuntimeError('PostgreSQL query retry loop exhausted unexpectedly.')


async def ensure_extensions() -> None:
    global _extensions_ensured
    if _extensions_ensured:
        return
    async with _EXTENSION_LOCK:
        if _extensions_ensured:
            return
        await _ensure_pools()
        sqls = [
            'CREATE EXTENSION IF NOT EXISTS vchord CASCADE',
            'CREATE EXTENSION IF NOT EXISTS psql_bm25s',
        ]
        for sql in sqls:
            await execute_query(sql, access_mode='primary')
            if GlobalConfig.DEBUG:
                logger.info('Init: %s', sql)
        _extensions_ensured = True


async def _prewarm_vector_indexes_on_pool(
    pool: AsyncConnectionPool,
    *,
    node_label: str,
    indexes: Sequence[str],
    timeout: str,
) -> None:
    async with pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                'SELECT set_config(%s, %s, false)',
                ('statement_timeout', timeout),
            )
            locked = False
            try:
                rows = await cur.execute(
                    'SELECT pg_try_advisory_lock(hashtext(%s)) AS locked',
                    (VECTOR_PREWARM_LOCK_KEY,),
                )
                row = await rows.fetchone()
                locked = bool(row and row.get('locked'))
                if not locked:
                    logger.info(
                        'Vector index prewarm skipped node=%s: advisory lock '
                        'already held by another worker.',
                        node_label,
                    )
                    return

                logger.info(
                    'Vector index prewarm started node=%s indexes=%s',
                    node_label,
                    len(indexes),
                )
                for index in indexes:
                    try:
                        await cur.execute(
                            'SELECT vchordrq_prewarm(%s::regclass) AS result',
                            (index,),
                        )
                        logger.info(
                            'Vector index prewarmed node=%s index=%s',
                            node_label,
                            index,
                        )
                    except Exception as exc:
                        logger.warning(
                            'Vector index prewarm failed node=%s index=%s: %s',
                            node_label,
                            index,
                            exc,
                        )
                logger.info('Vector index prewarm finished node=%s', node_label)
            finally:
                if locked:
                    await cur.execute(
                        'SELECT pg_advisory_unlock(hashtext(%s))',
                        (VECTOR_PREWARM_LOCK_KEY,),
                    )
                await cur.execute('RESET statement_timeout')


async def prewarm_vector_indexes(
    *,
    indexes: Optional[Sequence[str]] = None,
    timeout: Optional[str] = None,
) -> None:
    global _vector_prewarm_done
    if _vector_prewarm_done:
        return
    if not _env_flag('VECTOR_INDEX_PREWARM', default='true'):
        logger.info('Vector index prewarm disabled by VECTOR_INDEX_PREWARM.')
        _vector_prewarm_done = True
        return

    async with _VECTOR_PREWARM_LOCK:
        if _vector_prewarm_done:
            return
        await _ensure_pools()
        selected_indexes = list(
            indexes if indexes is not None else _env_list(
                'VECTOR_PREWARM_INDEXES',
                DEFAULT_VECTOR_PREWARM_INDEXES,
            )
        )
        if not selected_indexes:
            logger.info('Vector index prewarm skipped: no indexes configured.')
            _vector_prewarm_done = True
            return

        selected_timeout = timeout or os.getenv(
            'VECTOR_PREWARM_STATEMENT_TIMEOUT',
            '10min',
        )
        pools = list(dict.fromkeys(_read_pools))
        await asyncio.gather(*[
            _prewarm_vector_indexes_on_pool(
                pool,
                node_label=_pool_labels.get(id(pool), 'unknown'),
                indexes=selected_indexes,
                timeout=selected_timeout,
            )
            for pool in pools
        ])
        _vector_prewarm_done = True


async def execute(
    sql,
    values=None,
    log=False,
    autocommit=True,
    batch=False,
    access_mode='primary',
):
    del autocommit
    await ensure_extensions()
    if log or DEBUG:
        render_value = f' w/ {values}' if values else ''
        logger.info('Executing: %s%s', sql, render_value)
    if batch:
        results = []
        for value in values or []:
            results.append(
                await execute_query(
                    sql,
                    value,
                    access_mode=access_mode,
                )
            )
        return results
    return await execute_query(sql, values, access_mode=access_mode)


async def query(sql=None, values=None, **kwargs):
    return await execute(sql, values, **kwargs)


def normalize_row_data(
    data: Dict[str, Any],
    *,
    set_updated_at: bool = True,
) -> Dict[str, Any]:
    row = data.copy()
    for field in _JSONB_FIELDS:
        value = row.get(field)
        if value is None or value == '' or isinstance(value, Jsonb):
            continue
        row[field] = Jsonb(value)
    if set_updated_at and row.get('updated_at') is None:
        row['updated_at'] = datetime.datetime.now()
    return row


async def insert_rows(
    table_name: str,
    rows: Sequence[Dict[str, Any]] | Dict[str, Any],
    *,
    conflict_columns: Optional[Sequence[str]] = None,
    tail: str = '',
) -> List[list]:
    row_list = rows if isinstance(rows, list) else [rows]
    if not row_list:
        raise ValueError('rows is required')

    statements = []
    conflict_sql = ''
    if conflict_columns:
        conflict_sql = (
            f" ON CONFLICT ({', '.join(conflict_columns)}) DO NOTHING"
        )
    if tail:
        conflict_sql = f'{conflict_sql} {tail}'.rstrip()

    for row in row_list:
        prepared = normalize_row_data(row)
        items = list(prepared.items())
        columns = ', '.join(key for key, _ in items)
        placeholders = ', '.join(['%s'] * len(items))
        values = tuple(value for _, value in items)
        statements.append((
            f'INSERT INTO {table_name} ({columns}) '
            f'VALUES ({placeholders}){conflict_sql}',
            values,
        ))

    results = []
    for sql, values in statements:
        results.append(await query(sql, values))
    return results


__all__ = [
    'SCHEMA',
    'SUB_QUERY_COUNT',
    'bm25_candidate_k',
    'build_keyword_query',
    'build_multi_field_query',
    'build_phrase_query',
    'escape_query_term',
    'get_pool',
    'init_db',
    'clean_db',
    'query_db',
    'execute_query',
    'ensure_extensions',
    'execute',
    'index_name',
    'insert_rows',
    'normalize_keywords',
    'normalize_row_data',
    'prewarm_vector_indexes',
    'query',
    'schema_name',
    'table_name',
]
