import asyncio

import pytest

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


def test_get_chunks_ready_rejects_github_foreground_preprocessing():
    with pytest.raises(ValueError, match='not supported'):
        asyncio.run(
            tools.get_chunks_ready(
                'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
            )
        )


def test_query_chunks_in_document_supports_github(monkeypatch):
    async def fail_get_chunks_ready(*_args, **_kwargs):
        raise AssertionError('GitHub must not use foreground chunk prep')

    async def fake_readiness(document_id):
        assert document_id == 'GitHub:ii/docs@main:docs/guide.md'
        return {
            'exists': True,
            'ready': True,
            'content_hash': 'hash-ready',
            'total_count': 3,
            'matching_count': 3,
        }

    async def fake_encode(values, query=False):
        assert values == ['cuda setup']
        assert query is True
        return [[0.1, 0.2]]

    async def fake_query_chunks(**kwargs):
        assert kwargs['document_id_value'] == 'GitHub:ii/docs@main:docs/guide.md'
        assert kwargs['document_filter_sql'] == (
            '{alias}.document_id = %s AND {alias}.content_hash = %s'
        )
        assert kwargs['document_filter_values'] == (
            'GitHub:ii/docs@main:docs/guide.md',
            'hash-ready',
        )
        return ['chunk a', 'chunk b']

    monkeypatch.setattr(tools, 'get_chunks_ready', fail_get_chunks_ready)
    monkeypatch.setattr(
        tools,
        'get_github_document_chunk_readiness',
        fake_readiness,
    )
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


def test_query_chunks_in_document_reports_github_chunks_not_ready(monkeypatch):
    async def fail_get_chunks_ready(*_args, **_kwargs):
        raise AssertionError('GitHub must not use foreground chunk prep')

    async def fake_readiness(_document_id):
        return {
            'exists': True,
            'ready': False,
            'content_hash': 'hash-ready',
            'total_count': 0,
            'matching_count': 0,
        }

    monkeypatch.setattr(tools, 'get_chunks_ready', fail_get_chunks_ready)
    monkeypatch.setattr(
        tools,
        'get_github_document_chunk_readiness',
        fake_readiness,
    )

    with pytest.raises(Exception, match='background github-sync worker'):
        asyncio.run(
            tools.query_chunks_in_document(
                'GitHub:ii/docs@main:docs/guide.md',
                ['cuda setup'],
                2,
            )
        )
