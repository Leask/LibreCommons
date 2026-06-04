import asyncio

from lib import tools
from lib.retrieval import parse_identifier


def test_parse_identifier_supports_github_document_ids():
    source, id_type, value = parse_identifier(
        'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md'
    )

    assert source == 'github'
    assert id_type == 'repo_path'
    assert value == 'intelligent-internet/ii-commons-dev@main:docs/README.md'


def test_get_meta_by_id_dispatches_to_github(monkeypatch):
    called = []

    async def fake_get(identifier):
        called.append(identifier)
        return {'id': identifier, 'title': 'README'}

    monkeypatch.setattr(tools, 'get_github_document_meta_by_id', fake_get)

    result = asyncio.run(
        tools.get_meta_by_id(
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
        )
    )

    assert called == [
        'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
    ]
    assert result['title'] == 'README'


def test_get_markdown_by_id_dispatches_to_github(monkeypatch):
    called = []

    async def fake_get(identifier, *, return_content=False, fast=False):
        called.append((identifier, return_content, fast))
        return None, '# README'

    monkeypatch.setattr(tools, 'get_github_markdown_content', fake_get)

    result = asyncio.run(
        tools.get_markdown_by_id(
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md',
            return_content=True,
            fast=True,
        )
    )

    assert called == [(
        'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md',
        True,
        True,
    )]
    assert result == (None, '# README')


def test_get_chunks_ready_supports_github(monkeypatch):
    prepared = []

    async def fake_row(identifier):
        assert identifier == (
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
        )
        return {'content_hash': 'hash-1'}

    async def fake_stats(document_id, *, content_hash=None):
        assert document_id.startswith('GitHub:')
        assert content_hash == 'hash-1'
        return {'total_count': 0, 'matching_count': 0}

    async def fake_fetch_markdown(identifier):
        assert identifier == (
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
        )
        return '# README\nBody'

    async def fake_prepare(
        document_id,
        markdown,
        *,
        content_hash='',
        chunk_size=1024,
        chunk_overlap=1,
        dry_run=False,
    ):
        prepared.append((
            document_id,
            markdown,
            content_hash,
            chunk_size,
            chunk_overlap,
            dry_run,
        ))
        return True

    monkeypatch.setattr(tools, 'ensure_document_chunk_storage', lambda: asyncio.sleep(0))
    monkeypatch.setattr(tools, 'get_github_document_row_by_identifier', fake_row)
    monkeypatch.setattr(tools, '_get_chunk_readiness_stats', fake_stats)
    monkeypatch.setattr(tools, 'fetch_markdown_by_id_for_analysis', fake_fetch_markdown)
    monkeypatch.setattr(tools, 'prepare_document_chunks_for_markdown', fake_prepare)

    ready = asyncio.run(
        tools.get_chunks_ready(
            'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
        )
    )

    assert ready is True
    assert prepared == [(
        'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md',
        '# README\nBody',
        'hash-1',
        tools.GITHUB_DOCUMENT_CHUNK_SIZE,
        tools.GITHUB_DOCUMENT_CHUNK_OVERLAP,
        False,
    )]


def test_get_chunks_ready_rebuilds_stale_github_chunks(monkeypatch):
    deletes = []

    async def fake_row(_identifier):
        return {'content_hash': 'hash-new'}

    async def fake_stats(_document_id, *, content_hash=None):
        assert content_hash == 'hash-new'
        return {'total_count': 2, 'matching_count': 0}

    async def fake_fetch_markdown(_identifier):
        return '# Updated'

    async def fake_prepare(
        document_id,
        markdown,
        *,
        content_hash='',
        chunk_size=1024,
        chunk_overlap=1,
        dry_run=False,
    ):
        assert document_id == 'GitHub:ii/docs@main:guide.md'
        assert markdown == '# Updated'
        assert content_hash == 'hash-new'
        assert chunk_size == tools.GITHUB_DOCUMENT_CHUNK_SIZE
        assert chunk_overlap == tools.GITHUB_DOCUMENT_CHUNK_OVERLAP
        assert dry_run is False
        return True

    async def fake_execute(sql, values=None, *, access_mode='auto'):
        assert access_mode == 'primary'
        deletes.append((sql, values))
        return []

    monkeypatch.setattr(tools, 'ensure_document_chunk_storage', lambda: asyncio.sleep(0))
    monkeypatch.setattr(tools, 'get_github_document_row_by_identifier', fake_row)
    monkeypatch.setattr(tools, '_get_chunk_readiness_stats', fake_stats)
    monkeypatch.setattr(tools, 'fetch_markdown_by_id_for_analysis', fake_fetch_markdown)
    monkeypatch.setattr(tools, 'prepare_document_chunks_for_markdown', fake_prepare)
    monkeypatch.setattr(tools, 'execute_query', fake_execute)
    monkeypatch.setattr(tools.random, 'random', lambda: 1.0)

    ready = asyncio.run(
        tools.get_chunks_ready('GitHub:ii/docs@main:guide.md')
    )

    assert ready is True
    assert deletes == [(
        'DELETE FROM commons.sys_chunks WHERE document_id = %s',
        ('GitHub:ii/docs@main:guide.md',),
    )]


def test_query_chunks_in_document_supports_github(monkeypatch):
    async def fake_ready(document_id, dry_run=False):
        assert document_id == 'GitHub:ii/docs@main:docs/guide.md'
        assert dry_run is False
        return True

    async def fake_encode(values, query=False):
        assert values == ['cuda setup']
        assert query is True
        return [[0.1, 0.2]]

    async def fake_query_chunks(**kwargs):
        assert kwargs['document_id_value'] == 'GitHub:ii/docs@main:docs/guide.md'
        return ['chunk a', 'chunk b']

    monkeypatch.setattr(tools, 'get_chunks_ready', fake_ready)
    monkeypatch.setattr(tools, 'text_encode', fake_encode)
    monkeypatch.setattr(tools, 'query_hybrid_chunks_in_document', fake_query_chunks)
    monkeypatch.setattr(tools, 'rerank', lambda query, candidates: asyncio.sleep(0, result=[0.1, 0.9]))

    chunks = asyncio.run(
        tools.query_chunks_in_document(
            'GitHub:ii/docs@main:docs/guide.md',
            ['cuda setup'],
            2,
        )
    )

    assert chunks == ['chunk b', 'chunk a']
