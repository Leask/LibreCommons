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

    async def fake_query(sql, params=None):
        query_calls.append((sql, params))
        assert 'WHERE vector IS NULL' in sql
        return [{
            'id': '1',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': 'Introduction',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.1, 0.2]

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
    assert query_calls == [(
        f'SELECT id AS id, title, abstract, introduction '
        f'FROM {ARXIV_TABLE} '
        f'WHERE vector IS NULL '
        f'ORDER BY updated_at ASC, id ASC '
        f'LIMIT 1',
        None,
    )]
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


def test_pubmed_preprocess_worker_updates_vector_and_updated_at():
    execute_calls = []
    encode_calls = []

    async def fake_query(sql, params=None):
        del params
        assert (
            sql
            == f'SELECT pmcid AS id, title, abstract, introduction '
            f'FROM {PUBMED_TABLE} '
            f'WHERE vector IS NULL '
            f'ORDER BY updated_at ASC, pmcid ASC '
            f'LIMIT 1'
        )
        return [{
            'id': '11839593',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': '',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        encode_calls.append(text)
        return [0.3, 0.4]

    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='pubmed:PMC{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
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


def test_preprocess_worker_touches_updated_at_on_failure():
    execute_calls = []

    async def fake_query(sql, params=None):
        del sql, params
        return [{
            'id': '2',
            'title': 'Title',
            'abstract': 'Abstract',
            'introduction': '',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        del text
        raise RuntimeError('boom')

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


def test_preprocess_worker_returns_none_when_no_work():
    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='pubmed:PMC{id}',
        ),
        query_fn=lambda sql, params=None: [],
    )

    async def _empty_query(sql, params=None):
        del sql, params
        return []

    worker.query_fn = _empty_query

    assert asyncio.run(worker.run_cycle()) is None


def test_preprocess_worker_skips_empty_vector_text_without_error():
    execute_calls = []

    async def fake_query(sql, params=None):
        del sql, params
        return [{
            'id': '3',
            'title': '',
            'abstract': '',
            'introduction': '',
        }]

    async def fake_execute(sql, params):
        execute_calls.append((sql, params))
        return []

    async def fake_encode(text):
        raise AssertionError(f'encode should not be called: {text!r}')

    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='pubmed:PMC{id}',
        ),
        query_fn=fake_query,
        execute_fn=fake_execute,
        encode_fn=fake_encode,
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


def test_preprocess_worker_uses_one_second_cadence():
    assert PreprocessWorker.sleep_seconds == 1


def test_build_default_preprocessors_can_filter_by_dataset():
    from hamster.preprocess import build_default_preprocessors

    workers = build_default_preprocessors(['pubmed'])

    assert [worker.config.name for worker in workers] == ['pubmed']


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
