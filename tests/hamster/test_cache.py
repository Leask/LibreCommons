import asyncio

from hamster.cache import MarkdownCacheConfig, MarkdownCacheWorker
from lib.db import table_name
from lib.upstream import UpstreamBusyError, current_upstream_priority


ARXIV_TABLE = table_name('data_arxiv')
MD_QUEUE_TABLE = table_name('sys_md_queue')


def _queue_sql(sql: str) -> bool:
    return MD_QUEUE_TABLE in sql


async def _fake_release(**kwargs):
    del kwargs


def test_markdown_cache_worker_skips_upstream_when_cache_exists():
    query_calls = []
    execute_calls = []
    ensure_calls = []
    cache_checks = []

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params))
        if _queue_sql(sql):
            assert kwargs == {'access_mode': 'primary'}
            return []
        assert kwargs == {'access_mode': 'primary'}
        return [{
            'id': '2411.01830',
            'claim_key': 'markdown_backfill:arxiv:2411.01830',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        cache_checks.append(standard_id)
        return object()

    async def fake_ensure_cache(document_id):
        ensure_calls.append(document_id)
        return 'https://example.invalid/index.md', None

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 1, 'success': 1, 'deferred': 0, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert len(query_calls) == 2
    assert query_calls[0][1][1] == 'arxiv'
    assert f'FROM {ARXIV_TABLE} AS item' in query_calls[1][0]
    assert query_calls[1][1][:3] == ('markdown_backfill:arxiv',) * 3
    assert cache_checks == ['arxiv:2411.01830']
    assert ensure_calls == []
    assert execute_calls == [(
        f'UPDATE {ARXIV_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ('2411.01830',),
    )]


def test_markdown_cache_worker_uses_upstream_when_cache_missing():
    execute_calls = []
    ensure_calls = []
    cache_checks = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert kwargs == {'access_mode': 'primary'}
            return []
        assert kwargs == {'access_mode': 'primary'}
        del sql, params
        return [{
            'id': '2411.01830',
            'claim_key': 'markdown_backfill:arxiv:2411.01830',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        cache_checks.append(standard_id)
        if len(cache_checks) == 1:
            return None
        return object()

    async def fake_ensure_cache(document_id):
        ensure_calls.append(document_id)
        assert current_upstream_priority() == 'background'
        return 'https://example.invalid/index.md', None

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 1, 'success': 1, 'deferred': 0, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert ensure_calls == ['arxiv:2411.01830']
    assert cache_checks == ['arxiv:2411.01830', 'arxiv:2411.01830']
    assert execute_calls == [(
        f'UPDATE {ARXIV_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ('2411.01830',),
    )]


def test_markdown_cache_worker_touches_updated_at_on_failure():
    execute_calls = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert kwargs == {'access_mode': 'primary'}
            return []
        assert kwargs == {'access_mode': 'primary'}
        del sql, params
        return [{
            'id': '2411.01830',
            'claim_key': 'markdown_backfill:arxiv:2411.01830',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        del standard_id
        return None

    async def fake_ensure_cache(document_id):
        del document_id
        raise RuntimeError('boom')

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 1, 'success': 0, 'deferred': 0, 'errors': 1},
        'operations': [],
        'active': True,
    }
    assert execute_calls == [(
        f'UPDATE {ARXIV_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ('2411.01830',),
    )]


def test_markdown_cache_worker_defers_when_upstream_busy():
    execute_calls = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert kwargs == {'access_mode': 'primary'}
            return []
        assert kwargs == {'access_mode': 'primary'}
        del sql, params
        return [{
            'id': '2411.01830',
            'claim_key': 'markdown_backfill:arxiv:2411.01830',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        del standard_id
        return None

    async def fake_ensure_cache(document_id):
        del document_id
        raise UpstreamBusyError('busy')

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 1, 'success': 0, 'deferred': 1, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert execute_calls == []


def test_markdown_cache_worker_can_treat_missing_cache_as_noop():
    execute_calls = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert kwargs == {'access_mode': 'primary'}
            return []
        assert kwargs == {'access_mode': 'primary'}
        del sql, params
        return [{
            'id': '10554290',
            'claim_key': 'markdown_backfill:pubmed:10554290',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        del standard_id
        return None

    async def fake_ensure_cache(document_id):
        del document_id
        return None, None

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='pubmed',
            table_name=table_name('data_pubmed'),
            pk_field='pmcid',
            id_template='PMCID:PMC{id}',
            ensure_cache=fake_ensure_cache,
            missing_cache_is_error=False,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed',
        'stats': {'processed': 1, 'success': 0, 'deferred': 0, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert execute_calls == [(
        f'UPDATE {table_name("data_pubmed")} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE pmcid = %s',
        ('10554290',),
    )]


def test_markdown_cache_worker_prioritizes_queue_item():
    execute_calls = []
    ensure_calls = []
    cache_checks = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert params[1] == 'arxiv'
            assert kwargs == {'access_mode': 'primary'}
            return [{
                'unified_id': 'arXiv:2411.01830',
                'dataset': 'arxiv',
                'priority': 0,
                'claim_key': 'markdown_priority:arxiv:arXiv:2411.01830',
            }]
        assert kwargs == {'access_mode': 'primary'}
        del params
        raise AssertionError('normal table should not be queried')

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        cache_checks.append(standard_id)
        return object()

    async def fake_ensure_cache(document_id):
        ensure_calls.append(document_id)
        return 'https://example.invalid/index.md', None

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 1, 'success': 1, 'deferred': 0, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert cache_checks == ['arxiv:2411.01830']
    assert ensure_calls == []
    assert execute_calls[0] == (
        f'UPDATE {ARXIV_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ('2411.01830',),
    )
    assert 'DELETE FROM' in execute_calls[1][0]
    assert MD_QUEUE_TABLE in execute_calls[1][0]
    assert execute_calls[1][1] == ('arXiv:2411.01830',)


def test_markdown_cache_worker_keeps_queue_item_on_defer():
    execute_calls = []

    async def fake_query(sql, params=None, **kwargs):
        if _queue_sql(sql):
            assert params[1] == 'pubmed'
            assert kwargs == {'access_mode': 'primary'}
            return [{
                'unified_id': 'PMCID:PMC10554290',
                'dataset': 'pubmed',
                'priority': 0,
                'claim_key': 'markdown_priority:pubmed:PMCID:PMC10554290',
            }]
        assert kwargs == {'access_mode': 'primary'}
        del params
        raise AssertionError('normal table should not be queried')

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_cached_markdown(standard_id):
        del standard_id
        return None

    async def fake_ensure_cache(document_id):
        del document_id
        raise UpstreamBusyError('busy')

    worker = MarkdownCacheWorker(
        MarkdownCacheConfig(
            name='pubmed',
            table_name=table_name('data_pubmed'),
            pk_field='pmcid',
            id_template='PMCID:PMC{id}',
            ensure_cache=fake_ensure_cache,
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        cached_markdown_fn=fake_cached_markdown,
        release_claim_fn=_fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed',
        'stats': {'processed': 1, 'success': 0, 'deferred': 1, 'errors': 0},
        'operations': [],
        'active': True,
    }
    assert execute_calls == []
