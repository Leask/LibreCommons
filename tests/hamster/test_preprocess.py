import asyncio

from hamster.postprocess import _build_paper_vector_parts
from hamster.preprocess import DatasetConfig, PreprocessWorker
from lib.db import table_name


ARXIV_TABLE = table_name('data_arxiv')
PUBMED_TABLE = table_name('data_pubmed')


def test_preprocess_worker_updates_vector_and_updated_at():
    query_calls = []
    execute_calls = []
    encode_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        assert 'WHERE item.vector IS NULL' in sql
        assert 'INSERT INTO commons.sys_worker_claims' in sql
        return [{
            'id': '1',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': 'Introduction',
            'claim_key': 'preprocess:arxiv:1',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.1, 0.2]

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = PreprocessWorker(
        DatasetConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000001',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
        'stats': {
            'processed': 1,
            'success': 1,
            'skipped': 0,
            'errors': 0,
        },
        'operations': [],
        'active': True,
    }
    assert len(query_calls) == 1
    sql, params, kwargs = query_calls[0]
    assert f'FROM {ARXIV_TABLE} AS item' in sql
    assert 'ORDER BY item.updated_at ASC, item.id ASC' in sql
    assert params[:3] == ('preprocess:arxiv',) * 3
    assert kwargs == {'access_mode': 'primary'}
    assert encode_calls == [
        'Title\nTitle\nAbstract\nAbstract\nIntroduction\nIntroduction',
    ]
    assert execute_calls == [(
        f'UPDATE {ARXIV_TABLE} '
        f'SET vector = quantize_to_rabitq8(%s::vector), '
        f'updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ([0.1, 0.2], '1'),
    )]
    assert release_calls == [{
        'task_key': 'preprocess:arxiv:1',
        'worker_id': '00000000-0000-0000-0000-000000000001',
    }]


def test_pubmed_preprocess_worker_updates_vector_and_updated_at():
    execute_calls = []
    encode_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        assert f'FROM {PUBMED_TABLE} AS item' in sql
        assert 'ORDER BY item.updated_at ASC, item.pmcid ASC' in sql
        assert params[:3] == ('preprocess:pubmed',) * 3
        assert kwargs == {'access_mode': 'primary'}
        return [{
            'id': '11839593',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': '',
            'claim_key': 'preprocess:pubmed:11839593',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.3, 0.4]

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='PMCID:PMC{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000002',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed',
        'stats': {
            'processed': 1,
            'success': 1,
            'skipped': 0,
            'errors': 0,
        },
        'operations': [],
        'active': True,
    }
    assert encode_calls == ['Title\nTitle\nAbstract\nAbstract']
    assert execute_calls == [(
        f'UPDATE {PUBMED_TABLE} '
        f'SET vector = quantize_to_rabitq8(%s::vector), '
        f'updated_at = CURRENT_TIMESTAMP '
        f'WHERE pmcid = %s',
        ([0.3, 0.4], '11839593'),
    )]
    assert release_calls == [{
        'task_key': 'preprocess:pubmed:11839593',
        'worker_id': '00000000-0000-0000-0000-000000000002',
    }]


def test_preprocess_worker_touches_updated_at_on_failure():
    execute_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '2',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': '',
            'claim_key': 'preprocess:arxiv:2',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        del text
        raise RuntimeError('boom')

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = PreprocessWorker(
        DatasetConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000003',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'arxiv',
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
        f'UPDATE {ARXIV_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE id = %s',
        ('2',),
    )]
    assert release_calls == [{
        'task_key': 'preprocess:arxiv:2',
        'worker_id': '00000000-0000-0000-0000-000000000003',
    }]


def test_preprocess_worker_returns_none_when_no_work():
    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='PMCID:PMC{id}',
        ),
        query_fn=lambda sql, params=None: [],
    )

    async def _empty_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return []

    worker.query_fn = _empty_query

    assert asyncio.run(worker.run_cycle()) is None


def test_preprocess_worker_skips_empty_vector_text_without_error():
    execute_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': '3',
            'title': '',
            'abstract': '',
            'introduction': '',
            'claim_key': 'preprocess:pubmed:3',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        raise AssertionError(f'encode should not be called: {text!r}')

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='PMCID:PMC{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000004',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed',
        'stats': {
            'processed': 1,
            'success': 0,
            'skipped': 1,
            'errors': 0,
        },
        'operations': [],
        'active': True,
    }
    assert execute_calls == [(
        f'UPDATE {PUBMED_TABLE} '
        f'SET updated_at = CURRENT_TIMESTAMP '
        f'WHERE pmcid = %s',
        ('3',),
    )]
    assert release_calls == [{
        'task_key': 'preprocess:pubmed:3',
        'worker_id': '00000000-0000-0000-0000-000000000004',
    }]


def test_preprocess_worker_uses_one_second_cadence():
    assert PreprocessWorker.sleep_seconds == 1


def test_build_default_preprocessors_can_filter_by_dataset():
    from hamster.preprocess import build_default_preprocessors

    workers = build_default_preprocessors(['pubmed'])

    assert workers
    assert {worker.config.name for worker in workers} == {'pubmed'}


def test_build_paper_vector_parts_uses_title_abstract_intro_order():
    assert _build_paper_vector_parts(
        title='Title text',
        abstract='Abstract text',
        introduction='Introduction text',
    ) == [
        'Title\nTitle text',
        'Abstract\nAbstract text',
        'Introduction\nIntroduction text',
    ]


def test_build_paper_vector_parts_filters_empty_items():
    assert _build_paper_vector_parts(
        title='',
        abstract='Abstract text',
        introduction='',
    ) == [
        'Abstract\nAbstract text',
    ]
