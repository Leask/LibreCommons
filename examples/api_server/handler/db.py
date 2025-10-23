import json
import os
import random
import re
from typing import Dict, List, Optional, Tuple

from psycopg_pool import ConnectionPool
from uuid import uuid4

def _env_flag(*names: str, default: str = "false") -> bool:
    for name in names:
        value = os.getenv(name)
        if value is not None:
            return value.lower() == "true"
    return default.lower() == "true"


ENABLE_DB_REPLAY_LOGGING = _env_flag("REPLAY_DB_LOGGING", "ENABLE_DB_REPLAY_LOGGING")

SUB_QUERY_COUNT = 30

_primary_pool: Optional[ConnectionPool] = None
_read_pools: List[ConnectionPool] = []
_pool_labels: Dict[int, str] = {}


def escape_bm25_query_simple(q: str) -> str:
    if not isinstance(q, str):
        return q
    return q.replace("'", r"\'")


def _parse_nodes(default_port: Optional[str]) -> List[Tuple[str, str]]:
    nodes_env = os.getenv("POSTGRES_NODES")
    if nodes_env:
        nodes: List[Tuple[str, str]] = []
        for raw_node in nodes_env.split(","):
            raw_node = raw_node.strip()
            if not raw_node:
                continue
            if ":" in raw_node:
                host, port = raw_node.rsplit(":", 1)
            else:
                host, port = raw_node, default_port
            if not host or not port:
                raise EnvironmentError(
                    "Each entry in POSTGRES_NODES must include a host and port (host:port) or define POSTGRES_PORT"
                )
            nodes.append((host.strip(), port.strip()))
        if nodes:
            return nodes
    host = os.getenv("POSTGRES_HOST")
    port = os.getenv("POSTGRES_PORT")
    if not host or not port:
        raise EnvironmentError("No PostgreSQL hosts configured. Set POSTGRES_HOST/POSTGRES_PORT or POSTGRES_NODES.")
    return [(host.strip(), port.strip())]


def _ensure_pools() -> None:
    global _primary_pool, _read_pools
    if _primary_pool is not None:
        return

    postgres_user = os.getenv("POSTGRES_USER")
    postgres_password = os.getenv("POSTGRES_PASSWORD")
    postgres_db = os.getenv("POSTGRES_DB")
    postgres_port = os.getenv("POSTGRES_PORT")

    if not all([postgres_user, postgres_password, postgres_db]):
        raise EnvironmentError("One or more required PostgreSQL environment variables are missing.")

    nodes = _parse_nodes(postgres_port)
    pools: List[ConnectionPool] = []
    for index, (host, port) in enumerate(nodes):
        print(f"> Connecting to PostgreSQL node {index} at {host}:{port}...")
        pool = ConnectionPool(
            conninfo=f"postgresql://{postgres_user}:{postgres_password}@{host}:{port}/{postgres_db}",
            min_size=8,
            max_size=64,
            open=True,
        )
        pools.append(pool)
        _pool_labels[id(pool)] = f"{index} ({host}:{port})"

    _primary_pool = pools[0]
    _read_pools = pools if len(pools) > 1 else pools[:1]


def get_pool():
    """Backward-compatible accessor that always returns the primary (read/write) pool."""
    _ensure_pools()
    assert _primary_pool is not None
    return _primary_pool


def clean_db():
    global _primary_pool, _read_pools
    if _primary_pool:
        _primary_pool.close()
    for read_pool in _read_pools:
        # Avoid double-closing the primary when only one pool exists.
        if read_pool is not _primary_pool:
            read_pool.close()
    _primary_pool = None
    _read_pools = []
    _pool_labels.clear()


def clean():
    clean_db()


def _get_random_read_pool() -> ConnectionPool:
    _ensure_pools()
    assert _read_pools, "Read pools must be initialised"
    # When only the primary exists, _read_pools contains the primary once.
    return random.choice(_read_pools)


_READ_KEYWORDS = {"SELECT", "SHOW", "DESCRIBE"}
_WRITE_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "UPSERT",
    "MERGE",
    "CREATE",
    "ALTER",
    "DROP",
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "COPY",
}


def _should_use_read_pool(sql: Optional[str], access_mode: str) -> bool:
    if access_mode == "primary":
        return False
    if access_mode == "read":
        return True
    if not sql:
        return False
    match = re.match(r"\s*([a-zA-Z]+)", sql)
    if not match:
        return False
    keyword = match.group(1).upper()
    if keyword in _READ_KEYWORDS:
        return True
    if keyword in _WRITE_KEYWORDS:
        return False
    # Default to primary to keep consistency for unrecognised commands like WITH/EXPLAIN.
    return False


def _render_sql_for_logging(cur, sql, values):
    if not sql:
        return ""
    try:
        if values is None:
            return sql
        compiled = cur.mogrify(sql, values)
        if isinstance(compiled, bytes):
            return compiled.decode("utf-8", "replace")
        return str(compiled)
    except Exception:
        return sql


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
                return json.dumps({key: str(val) for key, val in values.items()}, ensure_ascii=False)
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
        f"\n[REPLAY DB {query_id}] role={role} node={node_label} requested_access={requested_access}",
        flush=True,
    )
    if compiled_sql:
        print("psql \"$REPLAY_DB_DSN\" <<'SQL'", flush=True)
        print(compiled_sql, flush=True)
        print("SQL", flush=True)
    if params_text:
        print(f"[REPLAY DB {query_id}] params={params_text}", flush=True)


def execute_query(sql, values=None, *, access_mode: str = "auto"):
    pool = _get_random_read_pool() if _should_use_read_pool(sql, access_mode) else get_pool()
    role = "primary" if pool is _primary_pool else "read"
    node_label = _pool_labels.get(id(pool), "unknown")
    print(f"[DB POOL {node_label}] {role} ---{sql}", flush=True)
    requested_access = access_mode
    with pool.connection() as conn:
        with conn.cursor() as cur:
            return query_db(
                cur,
                sql,
                values,
                query_meta={
                    "requested_access": requested_access,
                    "role": role,
                    "node_label": node_label,
                },
            )


def query_db(cur, sql=None, values=None, *, query_meta=None, **kwargs):
    query_id = uuid4().hex[:8]
    meta = query_meta or {}
    params_text = _format_db_params(values)
    compiled_sql = _render_sql_for_logging(cur, sql, values)
    _log_db_replay(
        query_id,
        compiled_sql,
        role=meta.get("role", "unknown"),
        node_label=meta.get("node_label", "unknown"),
        requested_access=meta.get("requested_access", "auto"),
        params_text=params_text,
    )
    try:
        cursor = cur.execute(sql, values, **kwargs)
        # Check if this is a SELECT query (has results)
        if cursor.description:
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            if ENABLE_DB_REPLAY_LOGGING:
                print(f"[REPLAY DB {query_id}] rows={len(results)}", flush=True)
            return [dict(zip(columns, row)) for row in results]
        else:
            # This is an INSERT/UPDATE/DELETE query, no results to return
            if ENABLE_DB_REPLAY_LOGGING:
                rowcount = cursor.rowcount if cursor.rowcount is not None else "unknown"
                print(f"[REPLAY DB {query_id}] rowcount={rowcount}", flush=True)
            return []
    except Exception as e:
        if ENABLE_DB_REPLAY_LOGGING:
            print(f"[REPLAY DB {query_id}] ERROR: {e}", flush=True)
        raise e


__all__ = [
    "SUB_QUERY_COUNT",
    "get_pool",
    "escape_bm25_query_simple",
    "execute_query",
    "query_db",
    "clean_db",
    "clean",
]
