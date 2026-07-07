import pytest

import lib.db as db
from lib.db import table_name


POLICY_CHUNKS_TABLE = table_name('data_policy_ca_chunks')
POLICY_DOC_TABLE = table_name('data_policy_ca')


class _DummyCursorContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False


class _DummyConnection:
    def cursor(self, **kwargs):
        del kwargs
        return _DummyCursorContext()


class _DummyConnectionContext:
    async def __aenter__(self):
        return _DummyConnection()

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False


class _DummyPool:
    def __init__(self, name: str):
        self.name = name

    def connection(self):
        return _DummyConnectionContext()


class _BufferedCursor:
    description = [('id',), ('name',)]

    def __init__(self, conn, rows):
        self.conn = conn
        self.rows = list(rows)
        self.fetchall_calls = 0

    async def execute(self, sql, values=None, **kwargs):
        del sql, values, kwargs
        return self

    async def fetchall(self):
        if self.conn.closed:
            raise RuntimeError('fetchall after connection closed')
        self.fetchall_calls += 1
        return list(self.rows)


class _BufferedCursorContext:
    def __init__(self, cursor: _BufferedCursor):
        self.cursor = cursor

    async def __aenter__(self):
        return self.cursor

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False


class _BufferedConnection:
    def __init__(self, rows):
        self.closed = False
        self.cursor_obj = _BufferedCursor(self, rows)

    def cursor(self, **kwargs):
        del kwargs
        return _BufferedCursorContext(self.cursor_obj)


class _BufferedConnectionContext:
    def __init__(self, pool):
        self.pool = pool
        self.conn = None

    async def __aenter__(self):
        self.conn = _BufferedConnection(self.pool.rows)
        self.pool.last_connection = self.conn
        return self.conn

    async def __aexit__(self, _exc_type, _exc, _tb):
        self.conn.closed = True
        return False


class _BufferedPool:
    def __init__(self, rows):
        self.rows = list(rows)
        self.last_connection = None

    def connection(self):
        return _BufferedConnectionContext(self)


class _FakeAsyncPool(_DummyPool):
    def __init__(self, conninfo, **kwargs):
        super().__init__(conninfo)
        self.conninfo = conninfo
        self.kwargs = kwargs
        self.opened = False
        self.closed = False

    async def open(self):
        self.opened = True

    async def close(self):
        self.closed = True


class _RecordingCursor:
    def __init__(self, *, locked: bool = True):
        self.locked = locked
        self.statements: list[tuple[str, tuple | None]] = []
        self._next_row = None

    async def execute(self, sql, values=None, **kwargs):
        del kwargs
        self.statements.append((sql, values))
        if 'pg_try_advisory_lock' in sql:
            self._next_row = {'locked': self.locked}
        else:
            self._next_row = None
        return self

    async def fetchone(self):
        return self._next_row


class _RecordingCursorContext:
    def __init__(self, cursor: _RecordingCursor):
        self.cursor = cursor

    async def __aenter__(self):
        return self.cursor

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False


class _RecordingConnection:
    def __init__(self, cursor: _RecordingCursor):
        self.cursor_obj = cursor

    def cursor(self, **kwargs):
        del kwargs
        return _RecordingCursorContext(self.cursor_obj)


class _RecordingConnectionContext:
    def __init__(self, cursor: _RecordingCursor):
        self.cursor = cursor

    async def __aenter__(self):
        return _RecordingConnection(self.cursor)

    async def __aexit__(self, _exc_type, _exc, _tb):
        return False


class _RecordingPool:
    def __init__(self, name: str, *, locked: bool = True):
        self.name = name
        self.cursor = _RecordingCursor(locked=locked)

    def connection(self):
        return _RecordingConnectionContext(self.cursor)


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_bm25_reads_use_read_pool():
    sql = f'SELECT id FROM {POLICY_CHUNKS_TABLE} WHERE content @@@ %s'

    assert db._should_use_read_pool(sql, 'read') is True


def test_psql_bm25s_function_reads_use_read_pool():
    sql = (
        'SELECT * FROM psql_bm25s_field_aware_query('
        "'commons.idx'::regclass, %s, %s, %s, %s)"
    )

    assert db._should_use_read_pool(sql, 'auto') is True


def test_regular_reads_still_use_read_pool():
    sql = f'SELECT * FROM {POLICY_DOC_TABLE} WHERE id = %s::uuid'

    assert db._should_use_read_pool(sql, 'read') is True


def test_read_only_cte_uses_read_pool_in_auto_mode():
    sql = """
    WITH input_ids AS (
        SELECT unnest(%s::text[]) AS match_value
    )
    SELECT *
    FROM commons.data_pubmed AS p
    JOIN input_ids AS ids ON p.pmcid = ids.match_value
    """

    assert db._should_use_read_pool(sql, 'auto') is True


def test_writable_cte_stays_on_primary_in_auto_mode():
    sql = """
    WITH deleted_rows AS (
        DELETE FROM commons.sys_cache
        WHERE touched_at < now()
        RETURNING id
    )
    SELECT count(*) FROM deleted_rows
    """

    assert db._should_use_read_pool(sql, 'auto') is False


@pytest.mark.anyio
async def test_read_pool_contains_primary_and_replicas(monkeypatch):
    monkeypatch.setenv('POSTGRES_NODES', 'primary.local:5432,replica.local:5432')
    monkeypatch.setenv('POSTGRES_USER', 'postgres')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'postgres')
    monkeypatch.setenv('POSTGRES_DB', 'common_knowledge')
    monkeypatch.delenv('POSTGRES_HOST', raising=False)
    monkeypatch.delenv('POSTGRES_PORT', raising=False)
    monkeypatch.setattr(db, '_primary_pool', None)
    monkeypatch.setattr(db, '_read_pools', [])
    monkeypatch.setattr(db, '_pool_labels', {})
    monkeypatch.setattr(db, '_pool_runtime_config', {})
    monkeypatch.setattr(db, 'AsyncConnectionPool', _FakeAsyncPool)
    monkeypatch.setattr(
        db,
        '_build_conninfo',
        lambda host, port, *_args: f'{host}:{port}',
    )

    await db._ensure_pools()

    assert db._primary_pool is db._read_pools[0]
    assert [pool.conninfo for pool in db._read_pools] == [
        'primary.local:5432',
        'replica.local:5432',
    ]


@pytest.mark.anyio
async def test_execute_query_keeps_bm25_reads_on_read_pool(monkeypatch):
    primary_pool = _DummyPool('primary')
    read_pool = _DummyPool('read')

    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [read_pool])
    monkeypatch.setattr(
        db,
        '_pool_labels',
        {
            id(primary_pool): 'primary',
            id(read_pool): 'read',
        },
    )

    async def fake_query_db(
        cur, sql=None, values=None, *, query_meta=None, **kwargs
    ):
        del cur, sql, values, kwargs
        return query_meta

    monkeypatch.setattr(db, 'query_db', fake_query_db)

    result = await db.execute_query(
        f'SELECT id FROM {POLICY_CHUNKS_TABLE} WHERE content @@@ %s',
        ('smoke-free campuses',),
        access_mode='read',
    )

    assert result['role'] == 'read'
    assert result['node_label'] == 'read'


@pytest.mark.anyio
async def test_execute_query_keeps_regular_reads_on_read_pool(monkeypatch):
    primary_pool = _DummyPool('primary')
    read_pool = _DummyPool('read')

    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [read_pool])
    monkeypatch.setattr(
        db,
        '_pool_labels',
        {
            id(primary_pool): 'primary',
            id(read_pool): 'read',
        },
    )

    async def fake_query_db(
        cur, sql=None, values=None, *, query_meta=None, **kwargs
    ):
        del cur, sql, values, kwargs
        return query_meta

    monkeypatch.setattr(db, 'query_db', fake_query_db)

    result = await db.execute_query(
        f'SELECT * FROM {POLICY_DOC_TABLE} WHERE id = %s::uuid',
        ('00000000-0000-0000-0000-000000000000',),
        access_mode='read',
    )

    assert result['role'] == 'read'
    assert result['node_label'] == 'read'


@pytest.mark.anyio
async def test_execute_query_materializes_results_before_connection_closes(
    monkeypatch,
):
    rows = [{'id': 1, 'name': 'alpha'}]
    pool = _BufferedPool(rows)

    monkeypatch.setattr(db, '_primary_pool', pool)
    monkeypatch.setattr(db, '_read_pools', [pool])
    monkeypatch.setattr(db, '_pool_labels', {id(pool): 'primary'})

    result = await db.execute_query('SELECT 1', access_mode='primary')

    assert result == rows
    assert pool.last_connection is not None
    assert pool.last_connection.closed is True
    assert pool.last_connection.cursor_obj.fetchall_calls == 1


@pytest.mark.anyio
async def test_execute_query_retries_read_after_db_restart(monkeypatch):
    primary_pool = _DummyPool('primary')
    read_pool = _DummyPool('read')

    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [read_pool])
    monkeypatch.setattr(
        db,
        '_pool_labels',
        {
            id(primary_pool): 'primary',
            id(read_pool): 'read',
        },
    )
    monkeypatch.setattr(db, 'DB_RETRY_ATTEMPTS', 2)

    prewarm_reasons: list[str] = []
    attempts = 0

    def fake_schedule(reason: str) -> None:
        prewarm_reasons.append(reason)

    async def fake_query_db(
        cur, sql=None, values=None, *, query_meta=None, **kwargs
    ):
        del cur, sql, values, kwargs
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise db.OperationalError(
                'terminating connection due to administrator command'
            )
        return query_meta

    monkeypatch.setattr(db, '_schedule_vector_prewarm_refresh', fake_schedule)
    monkeypatch.setattr(db, 'query_db', fake_query_db)

    result = await db.execute_query(
        f'SELECT * FROM {POLICY_DOC_TABLE}',
        access_mode='read',
    )

    assert attempts == 2
    assert prewarm_reasons == ['database reconnect on read']
    assert result['role'] == 'read'
    assert result['node_label'] == 'read'


@pytest.mark.anyio
async def test_execute_query_does_not_retry_writes_after_db_restart(
    monkeypatch,
):
    primary_pool = _DummyPool('primary')

    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [primary_pool])
    monkeypatch.setattr(db, '_pool_labels', {id(primary_pool): 'primary'})
    monkeypatch.setattr(db, 'DB_RETRY_ATTEMPTS', 2)

    prewarm_reasons: list[str] = []
    attempts = 0

    def fake_schedule(reason: str) -> None:
        prewarm_reasons.append(reason)

    async def fake_query_db(
        cur, sql=None, values=None, *, query_meta=None, **kwargs
    ):
        del cur, sql, values, query_meta, kwargs
        nonlocal attempts
        attempts += 1
        raise db.OperationalError(
            'terminating connection due to administrator command'
        )

    monkeypatch.setattr(db, '_schedule_vector_prewarm_refresh', fake_schedule)
    monkeypatch.setattr(db, 'query_db', fake_query_db)

    with pytest.raises(db.OperationalError):
        await db.execute_query(
            f'UPDATE {POLICY_DOC_TABLE} SET updated_at = now()',
            access_mode='primary',
        )

    assert attempts == 1
    assert prewarm_reasons == ['database reconnect on primary']


@pytest.mark.anyio
async def test_ensure_extensions_uses_existing_pool_without_reinit(monkeypatch):
    primary_pool = _DummyPool('primary')
    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [primary_pool])
    monkeypatch.setattr(db, '_extensions_ensured', False)

    init_calls: list[bool] = []
    ensure_pool_calls: list[bool] = []
    executed_sql: list[str] = []

    async def fake_init_db(**kwargs):
        del kwargs
        init_calls.append(True)

    async def fake_ensure_pools():
        ensure_pool_calls.append(True)

    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        del values, access_mode
        executed_sql.append(sql)
        return []

    monkeypatch.setattr(db, 'init_db', fake_init_db)
    monkeypatch.setattr(db, '_ensure_pools', fake_ensure_pools)
    monkeypatch.setattr(db, 'execute_query', fake_execute_query)

    await db.ensure_extensions()

    assert init_calls == []
    assert ensure_pool_calls == [True]
    assert any('CREATE EXTENSION IF NOT EXISTS vchord' in sql for sql in executed_sql)


@pytest.mark.anyio
async def test_prewarm_vector_indexes_runs_once_per_read_pool(monkeypatch):
    primary_pool = _RecordingPool('primary')
    replica_pool = _RecordingPool('replica')
    monkeypatch.setattr(db, '_primary_pool', primary_pool)
    monkeypatch.setattr(db, '_read_pools', [primary_pool, replica_pool])
    monkeypatch.setattr(
        db,
        '_pool_labels',
        {
            id(primary_pool): 'primary',
            id(replica_pool): 'replica',
        },
    )
    monkeypatch.setattr(db, '_vector_prewarm_done', False)
    monkeypatch.setenv('VECTOR_INDEX_PREWARM', 'true')

    await db.prewarm_vector_indexes(
        indexes=['commons.example_vector_idx'],
        timeout='1min',
    )

    for pool in (primary_pool, replica_pool):
        statements = [sql for sql, _ in pool.cursor.statements]
        assert any('set_config' in sql for sql in statements)
        assert any('pg_try_advisory_lock' in sql for sql in statements)
        assert any('vchordrq_prewarm' in sql for sql in statements)
        assert any('pg_advisory_unlock' in sql for sql in statements)
        assert statements[-1] == 'RESET statement_timeout'


@pytest.mark.anyio
async def test_prewarm_vector_indexes_skips_when_lock_is_held(monkeypatch):
    pool = _RecordingPool('replica', locked=False)
    monkeypatch.setattr(db, '_primary_pool', pool)
    monkeypatch.setattr(db, '_read_pools', [pool])
    monkeypatch.setattr(db, '_pool_labels', {id(pool): 'replica'})
    monkeypatch.setattr(db, '_vector_prewarm_done', False)
    monkeypatch.setenv('VECTOR_INDEX_PREWARM', 'true')

    await db.prewarm_vector_indexes(
        indexes=['commons.example_vector_idx'],
        timeout='1min',
    )

    statements = [sql for sql, _ in pool.cursor.statements]
    assert any('pg_try_advisory_lock' in sql for sql in statements)
    assert not any('vchordrq_prewarm' in sql for sql in statements)
    assert statements[-1] == 'RESET statement_timeout'
