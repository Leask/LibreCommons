import pytest

from lib import tools


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_preview_uses_public_cache_before_generation(monkeypatch):
    async def fake_get_meta_by_id(identifier):
        assert identifier == 'arXiv:2411.00786'
        return {'id': 'arXiv:2411.00786'}

    async def fake_cached_public_preview(standard_id):
        assert standard_id == 'arxiv:2411.00786'
        return 'https://cache.example.test/arxiv/index.png'

    async def fail_get_markdown(*_args, **_kwargs):
        raise AssertionError('preview should not fetch markdown on cache hit')

    async def fail_generate(*_args, **_kwargs):
        raise AssertionError('preview should not regenerate on cache hit')

    monkeypatch.setattr(tools, 'get_meta_by_id', fake_get_meta_by_id)
    monkeypatch.setattr(
        tools,
        'cached_public_markdown_preview_url',
        fake_cached_public_preview,
    )
    monkeypatch.setattr(tools, 'get_markdown_by_id', fail_get_markdown)
    monkeypatch.setattr(tools, 'generate_markdown_preview', fail_generate)

    assert await tools.get_preview_by_id('arXiv:2411.00786') == (
        'https://cache.example.test/arxiv/index.png'
    )
