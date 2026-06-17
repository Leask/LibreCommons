import asyncio

import pytest

import lib.tools as tools


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_get_chunks_ready_returns_when_vectors_already_exist(monkeypatch):
    async def fake_ensure_storage():
        return None

    async def fake_stats(document_id, *, content_hash=None):
        assert document_id == 'arxiv:2411.01830'
        assert content_hash is None
        return {'total_count': 3, 'matching_count': 3}

    async def fail_fetch(_document_id):
        raise AssertionError('markdown fetch should not run')

    monkeypatch.setattr(tools, 'ensure_document_chunk_storage', fake_ensure_storage)
    monkeypatch.setattr(tools, '_get_chunk_readiness_stats', fake_stats)
    monkeypatch.setattr(tools, 'fetch_markdown_by_id_for_analysis', fail_fetch)
    monkeypatch.setattr(tools.random, 'random', lambda: 1.0)

    assert await tools.get_chunks_ready('arxiv:2411.01830') is True


@pytest.mark.anyio
async def test_get_chunks_ready_streams_chunk_upserts(monkeypatch):
    insert_order: list[int] = []

    async def fake_ensure_storage():
        return None

    async def fake_stats(_document_id, *, content_hash=None):
        assert content_hash is None
        return {'total_count': 0, 'matching_count': 0}

    async def fake_fetch(_document_id):
        return 'ignored markdown'

    def fake_chunk(_markdown, **kwargs):
        assert kwargs == {}
        return ['first chunk', 'second chunk']

    async def fake_text_encode(value, query=False):
        assert query is False
        if value == 'first chunk':
            await asyncio.sleep(0.02)
            return [1.0, 0.0]
        await asyncio.sleep(0.0)
        return [0.0, 1.0]

    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        del access_mode
        normalized_sql = ' '.join(sql.split())
        if 'INSERT INTO commons.sys_chunks' in normalized_sql:
            assert 'chunk_policy_id' not in normalized_sql
            insert_order.append(values[1])
            assert values[2] == ''
            assert values[3] in {'first chunk', 'second chunk'}
            assert len(values) == 5
            return []
        if normalized_sql.startswith('DELETE FROM commons.sys_chunks'):
            return []
        raise AssertionError(f'unexpected sql: {normalized_sql}')

    monkeypatch.setattr(tools, 'ensure_document_chunk_storage', fake_ensure_storage)
    monkeypatch.setattr(tools, '_get_chunk_readiness_stats', fake_stats)
    monkeypatch.setattr(tools, 'fetch_markdown_by_id_for_analysis', fake_fetch)
    monkeypatch.setattr(tools, 'chunk', fake_chunk)
    monkeypatch.setattr(tools, 'text_encode', fake_text_encode)
    monkeypatch.setattr(tools, 'execute_query', fake_execute_query)
    monkeypatch.setattr(tools.random, 'random', lambda: 1.0)

    assert await tools.get_chunks_ready('arxiv:2411.01830') is True
    assert insert_order == [1, 0]


@pytest.mark.anyio
async def test_atomic_chunk_prepare_waits_for_all_embeddings(monkeypatch):
    execute_calls = []

    async def fake_ensure_storage():
        return None

    def fake_chunk(_markdown, **kwargs):
        assert kwargs == {'size': 1024, 'overlap': 1}
        return ['first chunk', 'second chunk']

    async def fake_text_encode(value, query=False):
        assert query is False
        if value == 'second chunk':
            raise RuntimeError('embedding failed')
        return [1.0, 0.0]

    async def fake_execute_query(*args, **kwargs):
        execute_calls.append((args, kwargs))
        return []

    monkeypatch.setattr(tools, 'ensure_document_chunk_storage', fake_ensure_storage)
    monkeypatch.setattr(tools, 'chunk', fake_chunk)
    monkeypatch.setattr(tools, 'text_encode', fake_text_encode)
    monkeypatch.setattr(tools, 'execute_query', fake_execute_query)

    with pytest.raises(RuntimeError, match='embedding failed'):
        await tools.prepare_document_chunks_for_markdown(
            'GitHub:ii/docs@main:guide.md',
            'ignored markdown',
            content_hash='hash-1',
            chunk_size=1024,
            chunk_overlap=1,
            atomic_replace=True,
        )

    assert execute_calls == []


@pytest.mark.anyio
async def test_fetch_markdown_for_analysis_falls_back_to_fast_markdown(
    monkeypatch,
):
    calls: list[tuple[bool, bool]] = []

    async def fake_get_markdown_by_id(
        identifier: str,
        return_content: bool = False,
        fast: bool = False,
    ):
        del identifier
        calls.append((return_content, fast))
        if return_content:
            return None, None
        if fast:
            return None, 'fallback markdown'
        return None, None

    monkeypatch.setattr(tools, 'get_markdown_by_id', fake_get_markdown_by_id)

    result = await tools.fetch_markdown_by_id_for_analysis('arxiv:2503.19779')

    assert result == 'fallback markdown'
    assert calls == [(True, False), (False, True)]


@pytest.mark.anyio
async def test_fetch_markdown_for_view_uses_expandable_placeholder(
    monkeypatch,
):
    async def fake_get_meta_by_id(identifier: str):
        assert identifier == 'doi:10.1000/example'
        return {'id': 'arXiv:2503.19779'}

    async def fake_fetch_markdown_by_id_for_analysis(identifier: str):
        assert identifier == 'arXiv:2503.19779'
        return '# Expanded Markdown\n\nDocument body.'

    monkeypatch.setattr(tools, 'get_meta_by_id', fake_get_meta_by_id)
    monkeypatch.setattr(
        tools,
        'fetch_markdown_by_id_for_analysis',
        fake_fetch_markdown_by_id_for_analysis,
    )

    placeholder = await tools.fetch_markdown_by_id_for_view(
        'doi:10.1000/example',
    )
    assert placeholder == 'MARKDOWN: arXiv:2503.19779'

    expanded = await tools.expand_markdown_placeholders(
        f'Please show this document:\n{placeholder}',
    )
    assert expanded == 'Please show this document:\n# Expanded Markdown\n\nDocument body.'


@pytest.mark.anyio
async def test_expand_markdown_placeholder_supports_github_identifier_at_sign(
    monkeypatch,
):
    identifier = 'GitHub:ii/docs@main:docs/README.md'

    async def fake_fetch_markdown_by_id_for_analysis(value: str):
        assert value == identifier
        return '# README\n\nDeep repo content.'

    monkeypatch.setattr(
        tools,
        'fetch_markdown_by_id_for_analysis',
        fake_fetch_markdown_by_id_for_analysis,
    )

    expanded = await tools.expand_markdown_placeholders(f'MARKDOWN: {identifier}')

    assert expanded == '# README\n\nDeep repo content.'
