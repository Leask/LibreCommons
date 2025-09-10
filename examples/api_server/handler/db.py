import os
from psycopg_pool import AsyncConnectionPool

SUB_QUERY_COUNT = 30

pool = None


def escape_bm25_query_simple(q: str) -> str:
    if not isinstance(q, str):
        return q
    return q.replace("'", r"\'")


async def get_pool():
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
    pool = AsyncConnectionPool(
        conninfo=f'postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}',
        open=False, min_size=3, max_size=1000
    )
    await pool.open()
    return pool


async def clean_db():
    global pool
    if pool:
        await pool.close()
        pool = None


async def clean():
    await clean_db()


async def execute_query(sql, values=None):
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            return await query_db(cur, sql, values)


async def query_db(cur, sql=None, values=None, **kwargs):
    try:
        cursor = await cur.execute(sql, values, **kwargs)
        # Check if this is a SELECT query (has results)
        if cursor.description:
            columns = [desc[0] for desc in cursor.description]
            results = await cursor.fetchall()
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
