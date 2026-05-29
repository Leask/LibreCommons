import asyncio

from hamster.github_preprocess import GitHubDocumentPreprocessWorker
from lib.github_repo import GITHUB_DOCUMENT_TABLE


def test_github_preprocess_worker_updates_vector():
    ensure_storage_calls = []
    ensure_chunk_calls = []
    query_calls = []
    execute_calls = []
    encode_calls = []
    prepare_chunk_calls = []
    mark_chunk_calls = []
    release_calls = []

    async def fake_ensure_storage():
        ensure_storage_calls.append(True)

    async def fake_ensure_chunk_storage():
        ensure_chunk_calls.append(True)

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        return [{
            'id': '00000000-0000-0000-0000-000000000101',
            'path': 'docs/guide.md',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'title': 'Guide',
            'content': '# Guide\nHello world',
            'content_hash': 'hash-1',
            'chunk_content_hash': None,
            'needs_vector': True,
            'claim_key': (
                'preprocess:github:'
                '00000000-0000-0000-0000-000000000101'
            ),
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.1, 0.2]

    async def fake_prepare_chunks(document_id, markdown):
        prepare_chunk_calls.append((document_id, markdown))
        return True

    async def fake_mark_chunks(identifier, *, content_hash):
        mark_chunk_calls.append((identifier, content_hash))

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        ensure_storage_fn=fake_ensure_storage,
        ensure_chunk_storage_fn=fake_ensure_chunk_storage,
        prepare_chunks_fn=fake_prepare_chunks,
        mark_chunks_indexed_fn=fake_mark_chunks,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000111',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'github',
        'stats': {
            'processed': 1,
            'success': 1,
            'skipped': 0,
            'errors': 0,
        },
        'operations': [],
        'active': True,
    }
    assert ensure_storage_calls == [True]
    assert ensure_chunk_calls == [True]
    sql, params, kwargs = query_calls[0]
    assert f'FROM {GITHUB_DOCUMENT_TABLE} AS item' in sql
    assert 'INNER JOIN commons.data_github_repo AS repo' in sql
    assert 'WHERE item.active = TRUE' in sql
    assert 'item.vector IS NULL' in sql
    assert 'item.chunk_content_hash IS DISTINCT FROM item.content_hash' in sql
    assert params[:3] == ('preprocess:github',) * 3
    assert kwargs == {'access_mode': 'primary'}
    assert encode_calls == ['Title\nGuide\nContent\n# Guide\nHello world']
    assert prepare_chunk_calls == [(
        'GitHub:ii/docs@main:docs/guide.md',
        '# Guide\nHello world',
    )]
    assert mark_chunk_calls == [(
        'GitHub:ii/docs@main:docs/guide.md',
        'hash-1',
    )]
    assert execute_calls == [(
        f'UPDATE {GITHUB_DOCUMENT_TABLE} '
        f'SET vector = quantize_to_rabitq8(%s::vector), '
        f'updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s::uuid',
        ([0.1, 0.2], '00000000-0000-0000-0000-000000000101'),
    )]
    assert release_calls == [{
        'task_key': (
            'preprocess:github:'
            '00000000-0000-0000-0000-000000000101'
        ),
        'worker_id': '00000000-0000-0000-0000-000000000111',
    }]


def test_github_preprocess_worker_touches_updated_at_on_failure():
    execute_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '00000000-0000-0000-0000-000000000202',
            'path': 'docs/guide.md',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'title': 'Guide',
            'content': 'content',
            'content_hash': 'hash-2',
            'chunk_content_hash': None,
            'needs_vector': True,
            'claim_key': (
                'preprocess:github:'
                '00000000-0000-0000-0000-000000000202'
            ),
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        del text
        raise RuntimeError('boom')

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        ensure_storage_fn=lambda: asyncio.sleep(0),
        ensure_chunk_storage_fn=lambda: asyncio.sleep(0),
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000222',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'github',
        'stats': {
            'processed': 1,
            'success': 0,
            'skipped': 0,
            'errors': 1,
        },
        'operations': [],
        'active': True,
    }
    assert execute_calls == [(
        f'UPDATE {GITHUB_DOCUMENT_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s::uuid',
        ('00000000-0000-0000-0000-000000000202',),
    )]
    assert release_calls == [{
        'task_key': (
            'preprocess:github:'
            '00000000-0000-0000-0000-000000000202'
        ),
        'worker_id': '00000000-0000-0000-0000-000000000222',
    }]


def test_github_preprocess_worker_can_refresh_chunks_without_vector():
    execute_calls = []
    prepare_chunk_calls = []
    mark_chunk_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '00000000-0000-0000-0000-000000000303',
            'path': 'docs/chapter.md',
            'owner': 'ii',
            'repo': 'book',
            'branch': 'main',
            'title': 'Chapter',
            'content': '# Chapter\nBody',
            'content_hash': 'hash-new',
            'chunk_content_hash': 'hash-old',
            'needs_vector': False,
            'claim_key': (
                'preprocess:github:'
                '00000000-0000-0000-0000-000000000303'
            ),
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_prepare_chunks(document_id, markdown):
        prepare_chunk_calls.append((document_id, markdown))
        return True

    async def fake_mark_chunks(identifier, *, content_hash):
        mark_chunk_calls.append((identifier, content_hash))

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=lambda text: asyncio.sleep(0, result=[0.1, 0.2]),
        ensure_storage_fn=lambda: asyncio.sleep(0),
        ensure_chunk_storage_fn=lambda: asyncio.sleep(0),
        prepare_chunks_fn=fake_prepare_chunks,
        mark_chunks_indexed_fn=fake_mark_chunks,
        release_claim_fn=lambda **kwargs: asyncio.sleep(0),
    )

    result = asyncio.run(worker.run_cycle())

    assert result['stats']['success'] == 1
    assert execute_calls == []
    assert prepare_chunk_calls == [(
        'GitHub:ii/book@main:docs/chapter.md',
        '# Chapter\nBody',
    )]
    assert mark_chunk_calls == [(
        'GitHub:ii/book@main:docs/chapter.md',
        'hash-new',
    )]
