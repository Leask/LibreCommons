import os
from psycopg_pool import ConnectionPool

SUB_QUERY_COUNT = 1000

pool = None


def escape_bm25_query_simple(q: str) -> str:
    if not isinstance(q, str):
        return q
    return q.replace("'", r"\'")


def get_pool():
    global pool
    if pool is not None:
        return pool
    POSTGRES_HOST = os.getenv('POSTGRES_HOST')
    POSTGRES_PORT = os.getenv('POSTGRES_PORT')
    POSTGRES_USER = os.getenv('POSTGRES_USER')
    POSTGRES_PASSWORD = os.getenv('POSTGRES_PASSWORD')
    POSTGRES_DB = os.getenv('POSTGRES_DB')
    if not all([POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB]):
        raise EnvironmentError("One or more required environment variables are missing.")

    print(f"> Connecting to PostgreSQL at {POSTGRES_HOST}:{POSTGRES_PORT}...")
    print(f"> Using database: {POSTGRES_DB}")
    pool = ConnectionPool(
        conninfo=f'postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}',
        min_size=3, max_size=1000, open=True
    )
    return pool


def clean_db():
    global pool
    if pool:
        pool.close()
        pool = None


def clean():
    clean_db()


def execute_query(sql, values=None):
    pool = get_pool()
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
