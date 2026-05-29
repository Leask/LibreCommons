import asyncio

from hamster.cleanup import CleanupWorker, SYS_CACHE_TABLE, SYS_CHUNKS_TABLE


def test_cleanup_worker_deletes_old_documents_by_document_group():
    query_calls = []
    ensure_calls = []
    claim_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        if len(query_calls) == 1:
            return [{
                'total_documents': 1005,
                'deleted_documents': 5,
                'deleted_chunks': 17,
            }]
        if len(query_calls) == 2:
            return [{
                'total_entries': 100010,
                'deleted_entries': 10,
            }]
        return [{
            'total_entries': 200,
            'deleted_entries': 7,
        }]

    async def fake_ensure_run_storage():
        ensure_calls.append(True)

    async def fake_ensure_storage():
        ensure_calls.append(True)

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return True

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = CleanupWorker(
        query_fn=fake_query,
        ensure_chunk_storage_fn=fake_ensure_storage,
        ensure_cache_storage_fn=fake_ensure_storage,
        ensure_hamster_run_storage_fn=fake_ensure_run_storage,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000006',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'cleanup',
        'stats': {
            'checked': 3,
            'deleted_documents': 5,
            'deleted_chunks': 17,
            'deleted_cache_entries': 10,
            'deleted_run_entries': 7,
            'errors': 0,
        },
        'operations': [],
        'active': True,
    }
    assert ensure_calls == [True, True, True]
    assert len(query_calls) == 3
    sql, params, kwargs = query_calls[0]
    assert f'FROM {SYS_CHUNKS_TABLE}' in sql
    assert 'GROUP BY document_id' in sql
    assert 'ORDER BY last_seen DESC, document_id DESC' in sql
    assert f'DELETE FROM {SYS_CHUNKS_TABLE} AS chunk' in sql
    assert params == (1000,)
    assert kwargs == {'access_mode': 'primary'}
    sql, params, kwargs = query_calls[1]
    assert f'FROM {SYS_CACHE_TABLE}' in sql
    assert 'ORDER BY touched_at DESC, id DESC' in sql
    assert f'DELETE FROM {SYS_CACHE_TABLE} AS cache' in sql
    assert params == (100000,)
    assert kwargs == {'access_mode': 'primary'}
    sql, params, kwargs = query_calls[2]
    assert 'DELETE FROM commons.sys_hamster_runs' in sql
    assert params == (30,)
    assert kwargs == {'access_mode': 'primary'}
    assert claim_calls == [{
        'task_key': 'maintenance:cleanup',
        'task_type': 'cleanup',
        'worker_id': '00000000-0000-0000-0000-000000000006',
        'lease_seconds': worker.lease_seconds,
    }]
    assert release_calls == [{
        'task_key': 'maintenance:cleanup',
        'worker_id': '00000000-0000-0000-0000-000000000006',
    }]
def test_cleanup_worker_runs_every_cycle():
    query_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        query_calls.append(True)
        if len(query_calls) % 3 == 1:
            return [{
                'total_documents': 1000,
                'deleted_documents': 0,
                'deleted_chunks': 0,
            }]
        if len(query_calls) % 3 == 2:
            return [{
                'total_entries': 100000,
                'deleted_entries': 0,
            }]
        return [{
            'total_entries': 100000,
            'deleted_entries': 0,
        }]

    async def fake_ensure_storage():
        return None

    async def fake_claim(**kwargs):
        del kwargs
        return True

    async def fake_release(**kwargs):
        del kwargs

    worker = CleanupWorker(
        query_fn=fake_query,
        ensure_chunk_storage_fn=fake_ensure_storage,
        ensure_cache_storage_fn=fake_ensure_storage,
        ensure_hamster_run_storage_fn=fake_ensure_storage,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
    )

    first = asyncio.run(worker.run_cycle())
    second = asyncio.run(worker.run_cycle())
    third = asyncio.run(worker.run_cycle())

    assert first is not None
    assert second is not None
    assert third is not None
    assert len(query_calls) == 9


def test_cleanup_worker_reports_errors_and_runs_again_next_cycle():
    ensure_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        raise RuntimeError('boom')

    async def fake_ensure_storage():
        ensure_calls.append(True)

    async def fake_claim(**kwargs):
        del kwargs
        return True

    async def fake_release(**kwargs):
        del kwargs

    worker = CleanupWorker(
        query_fn=fake_query,
        ensure_chunk_storage_fn=fake_ensure_storage,
        ensure_cache_storage_fn=fake_ensure_storage,
        ensure_hamster_run_storage_fn=fake_ensure_storage,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
    )

    first = asyncio.run(worker.run_cycle())
    second = asyncio.run(worker.run_cycle())

    assert first == {
        'dataset': 'cleanup',
        'stats': {
            'checked': 3,
            'deleted_documents': 0,
            'deleted_chunks': 0,
            'deleted_cache_entries': 0,
            'deleted_run_entries': 0,
            'errors': 1,
        },
        'operations': [],
        'active': True,
    }
    assert second == first
    assert ensure_calls == [True, True]
