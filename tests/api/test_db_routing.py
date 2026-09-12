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


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_explicit_reads_use_read_pool():
    sql = f'SELECT id FROM {POLICY_CHUNKS_TABLE} WHERE content = %s'

    assert db._should_use_read_pool(sql, 'read') is True


def test_ii42_query_reads_use_read_pool():
    sql = (
        'SELECT * FROM ii42_query('
        "'commons.idx'::regclass, %s, %s)"
    )

    assert db._should_use_read_pool(sql, 'auto') is True


def test_regular_reads_still_use_read_pool():
    sql = f'SELECT * FROM {POLICY_DOC_TABLE} WHERE id = %s::uuid'

    assert db._should_use_read_pool(sql, 'read') is True


@pytest.mark.anyio
async def test_execute_query_keeps_ii42_reads_on_read_pool(monkeypatch):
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
        'SELECT * FROM ii42_query('
        "'commons.idx'::regclass, %s, %s)",
        ('smoke-free campuses', 10),
        access_mode='read',
    )

    assert result['role'] == 'read'
    assert result['node_label'] == 'read'


@pytest.mark.anyio
async def test_execute_query_async_keeps_regular_reads_on_read_pool(monkeypatch):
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
