import asyncio

from hamster.postprocess import _build_paper_vector_parts
from hamster.preprocess import DatasetConfig, PreprocessWorker
from lib.schema import table_name


ARXIV_TABLE = table_name('data_arxiv')
PUBMED_TABLE = table_name('data_pubmed')


def test_preprocess_worker_marks_success_and_failure():
    executed = []

    async def fake_query(sql, params):
        assert 'WHERE stage IN (0, 1)' in sql
        assert params == (100,)
        return [{'id': 1, 'stage': 1}, {'id': 2, 'stage': 0}]

    async def fake_execute(sql, params):
        executed.append((sql, params))
        if 'RETURNING' in sql and 'SET stage = 2' in sql:
            return [{'id': params[0]}]
        return []

    async def fake_process(document_id):
        if document_id.endswith(':2'):
            raise RuntimeError('boom')
        return True

    worker = PreprocessWorker(
        DatasetConfig(
            name='arxiv',
            table_name=ARXIV_TABLE,
            pk_field='id',
            id_template='arxiv:{id}',
        ),
        process_document=fake_process,
        query_fn=fake_query,
        execute_fn=fake_execute,
    )

    async def fake_sleep(seconds):
        del seconds
        return None

    original_sleep = asyncio.sleep
    asyncio.sleep = fake_sleep
    try:
        result = asyncio.run(worker.run_cycle())
    finally:
        asyncio.sleep = original_sleep

    assert result == {
        'dataset': 'arxiv',
        'stats': {'processed': 2, 'success': 1, 'errors': 1},
        'operations': [],
        'active': True,
    }
    assert executed == [
        (
            f'UPDATE {ARXIV_TABLE} SET stage = 2 '
            'WHERE id = %s AND stage >= 1 '
            'AND vector IS NOT NULL RETURNING id',
            (1,),
        ),
        (
            f'UPDATE {ARXIV_TABLE} SET stage = -1 '
            'WHERE id = %s AND stage = 0 '
            'RETURNING id',
            (2,),
        ),
    ]


def test_preprocess_worker_returns_none_when_no_work():
    worker = PreprocessWorker(
        DatasetConfig(
            name='pubmed',
            table_name=PUBMED_TABLE,
            pk_field='pmcid',
            id_template='pubmed:PMC{id}',
        ),
        process_document=lambda document_id: None,
        query_fn=lambda sql, params: [],
        execute_fn=lambda sql, params: None,
    )
    async def _noop(document_id):
        return None

    worker.process_document = _noop
    worker.query_fn = lambda sql, params: []
    worker.execute_fn = lambda sql, params: None

    async def _empty_query(sql, params):
        return []

    async def _empty_execute(sql, params):
        return None

    worker.query_fn = _empty_query
    worker.execute_fn = _empty_execute

    assert asyncio.run(worker.run_cycle()) is None


def test_preprocess_worker_sleeps_between_documents_only():
    sleep_calls = []

    async def fake_query(sql, params):
        del sql, params
        return [{'id': 1}, {'id': 2}]

    async def fake_execute(sql, params):
        del sql, params
        return None

    async def fake_process(document_id):
        del document_id
        return True

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    worker = PreprocessWorker(
        DatasetConfig(
            name='arxiv',
            table_name='arxiv',
            pk_field='id',
            id_template='arxiv:{id}',
        ),
        process_document=fake_process,
        query_fn=fake_query,
        execute_fn=fake_execute,
    )

    original_sleep = asyncio.sleep
    asyncio.sleep = fake_sleep
    try:
        asyncio.run(worker.run_cycle())
    finally:
        asyncio.sleep = original_sleep

    assert sleep_calls == [3]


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
