import os
import random
import re
from typing import Dict, List, Optional, Tuple

from psycopg_pool import ConnectionPool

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
            min_size=3,
            max_size=1000,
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


def execute_query(sql, values=None, *, access_mode: str = "auto"):
    pool = _get_random_read_pool() if _should_use_read_pool(sql, access_mode) else get_pool()
    role = "primary" if pool is _primary_pool else "read"
    node_label = _pool_labels.get(id(pool), "unknown")
    print(f"> execute_query using {role} PostgreSQL node {node_label}")
    with pool.connection() as conn:
        with conn.cursor() as cur:
            return query_db(cur, sql, values)


def query_db(cur, sql=None, values=None, **kwargs):
    try:
        cursor = cur.execute(sql, values, **kwargs)
        # Check if this is a SELECT query (has results)
        if cursor.description:
            columns = [desc[0] for desc in cursor.description]
            results = cursor.fetchall()
            return [dict(zip(columns, row)) for row in results]
        else:
            # This is an INSERT/UPDATE/DELETE query, no results to return
            return []
    except Exception as e:
        print(f"Error executing or fetching from query: {e}")
        print(f"SQL: {sql}")
        print(f"Values: {values}")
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
