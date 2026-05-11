import asyncio

from lib import worker_claims


def test_try_claim_worker_task_uses_primary_claim_table(monkeypatch):
    calls = []

    async def fake_ensure_storage():
        calls.append(('ensure', None, None, None))

    async def fake_query(sql, params=None, **kwargs):
        calls.append(('query', sql, params, kwargs))
        return [{'task_key': 'task:1'}]

    monkeypatch.setattr(
        worker_claims,
        'ensure_worker_claim_storage',
        fake_ensure_storage,
    )
    monkeypatch.setattr(worker_claims, 'query', fake_query)

    claimed = asyncio.run(
        worker_claims.try_claim_worker_task(
            task_key='task:1',
            task_type='test',
            worker_id='00000000-0000-0000-0000-000000000001',
            lease_seconds=300,
        )
    )

    assert claimed is True
    assert calls[0][0] == 'ensure'
    _, sql, params, kwargs = calls[1]
    assert 'INSERT INTO commons.sys_worker_claims AS claims' in sql
    assert 'ON CONFLICT (task_key) DO UPDATE' in sql
    assert params == (
        'task:1',
        'test',
        '00000000-0000-0000-0000-000000000001',
        300,
    )
    assert kwargs == {'access_mode': 'primary'}


def test_release_worker_claim_deletes_only_owner_claim(monkeypatch):
    calls = []

    async def fake_execute(sql, params=None, **kwargs):
        calls.append((sql, params, kwargs))
        return []

    monkeypatch.setattr(worker_claims, 'execute_query', fake_execute)

    asyncio.run(
        worker_claims.release_worker_claim(
            task_key='task:1',
            worker_id='00000000-0000-0000-0000-000000000001',
        )
    )

    assert len(calls) == 1
    sql, params, kwargs = calls[0]
    assert 'DELETE FROM commons.sys_worker_claims' in sql
    assert 'AND worker_id = %s::uuid' in sql
    assert params == (
        'task:1',
        '00000000-0000-0000-0000-000000000001',
    )
    assert kwargs == {'access_mode': 'primary'}
