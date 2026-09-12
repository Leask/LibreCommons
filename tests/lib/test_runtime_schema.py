import pytest

from lib.runtime_schema import (
    RequiredColumn,
    verify_required_columns,
    verify_required_relations,
)


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_verify_required_relations_passes_existing_relations(monkeypatch):
    calls = []

    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        calls.append((sql, values, access_mode))
        return []

    monkeypatch.setattr(
        'lib.runtime_schema.execute_query',
        fake_execute_query,
    )

    await verify_required_relations(
        ['commons.sys_cache', 'commons.sys_cache'],
        label='test schema',
    )

    assert calls[0][1] == (['commons.sys_cache'],)
    assert calls[0][2] == 'primary'


@pytest.mark.anyio
async def test_verify_required_relations_fails_missing_relation(monkeypatch):
    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        del sql, values, access_mode
        return [{'name': 'commons.missing'}]

    monkeypatch.setattr(
        'lib.runtime_schema.execute_query',
        fake_execute_query,
    )

    with pytest.raises(RuntimeError, match='commons.missing'):
        await verify_required_relations(
            ['commons.missing'],
            label='test schema',
        )


@pytest.mark.anyio
async def test_verify_required_columns_fails_missing_column(monkeypatch):
    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        del sql, values, access_mode
        return [{
            'schema_name': 'commons',
            'table_name': 'sys_locks',
            'column_name': 'last_owner',
        }]

    monkeypatch.setattr(
        'lib.runtime_schema.execute_query',
        fake_execute_query,
    )

    with pytest.raises(RuntimeError, match='commons.sys_locks.last_owner'):
        await verify_required_columns([
            RequiredColumn('commons', 'sys_locks', 'last_owner'),
        ])
