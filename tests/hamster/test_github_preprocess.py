import asyncio

from hamster.github_preprocess import GitHubDocumentPreprocessWorker
from lib.github_repo import GITHUB_DOCUMENT_TABLE


def test_github_preprocess_worker_updates_vector():
    ensure_storage_calls = []
    query_calls = []
    execute_calls = []
    encode_calls = []
    release_calls = []
    markdown_calls = []

    async def fake_ensure_storage():
        ensure_storage_calls.append(True)

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        return [{
            'id': '00000000-0000-0000-0000-000000000101',
            'path': 'docs/guide.md',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'title': 'Guide',
            'content_ref': 'github/cache/key/index.md',
            'content_preview': '# Guide',
            'content_hash': 'hash-1',
            'commit_sha': 'commit-1',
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

    async def fake_markdown(item):
        markdown_calls.append(item)
        return '# Guide\nHello world'

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        ensure_storage_fn=fake_ensure_storage,
        release_claim_fn=fake_release,
        markdown_fn=fake_markdown,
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
    sql, params, kwargs = query_calls[0]
    assert f'FROM {GITHUB_DOCUMENT_TABLE} AS item' in sql
    assert 'INNER JOIN commons.data_github_repo AS repo' in sql
    assert 'WHERE item.active = TRUE' in sql
    assert 'item.vector IS NULL' in sql
    assert params[:3] == ('preprocess:github',) * 3
    assert kwargs == {'access_mode': 'primary'}
    assert len(markdown_calls) == 1
    assert markdown_calls[0]['commit_sha'] == 'commit-1'
    assert encode_calls == ['Title\nGuide\nContent\n# Guide\nHello world']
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


def test_github_preprocess_worker_uses_markdown_helper():
    encode_calls = []
    markdown_calls = []
    markdown_content = '# Guide\nCached full markdown'

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '00000000-0000-0000-0000-000000000102',
            'path': 'docs/guide.md',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'title': 'Guide',
            'content_preview': '# Guide',
            'content_ref': 'github/cache/key/index.md',
            'content_hash': 'hash-1',
            'commit_sha': 'commit-1',
            'needs_vector': True,
            'claim_key': (
                'preprocess:github:'
                '00000000-0000-0000-0000-000000000102'
            ),
        }]

    async def fake_execute(sql, params):
        del sql, params
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.1, 0.2]

    async def fake_markdown(item):
        markdown_calls.append(item)
        return markdown_content

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        ensure_storage_fn=lambda: asyncio.sleep(0),
        release_claim_fn=lambda **kwargs: asyncio.sleep(0),
        markdown_fn=fake_markdown,
    )

    result = asyncio.run(worker.run_cycle())

    assert result['stats']['success'] == 1
    assert len(markdown_calls) == 1
    assert markdown_calls[0]['content_ref'] == 'github/cache/key/index.md'
    assert encode_calls == [
        'Title\nGuide\nContent\n# Guide\nCached full markdown'
    ]


def test_github_preprocess_worker_touches_updated_at_on_failure():
    execute_calls = []
    release_calls = []
    markdown_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '00000000-0000-0000-0000-000000000202',
            'path': 'docs/guide.md',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'title': 'Guide',
            'content_ref': 'github/cache/key/index.md',
            'content_preview': '# Guide',
            'content_hash': 'hash-1',
            'commit_sha': 'commit-1',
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

    async def fake_markdown(item):
        markdown_calls.append(item)
        return '# Guide\ncontent'

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = GitHubDocumentPreprocessWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        ensure_storage_fn=lambda: asyncio.sleep(0),
        release_claim_fn=fake_release,
        markdown_fn=fake_markdown,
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
