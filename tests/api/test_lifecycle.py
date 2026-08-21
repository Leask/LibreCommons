import pytest

import api.lifecycle as lifecycle


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_api_lifecycle_initializes_shared_resources(monkeypatch):
    calls: list[str] = []

    def fake_ensure_reranker_ready():
        calls.append('reranker')

    async def fake_init_db(**kwargs):
        del kwargs
        calls.append('init_db')

    async def fake_init_session_schema():
        calls.append('session')

    async def fake_ensure_api_key_storage():
        calls.append('api_keys')

    async def fake_ensure_usage_storage():
        calls.append('usage')

    async def fake_ensure_query_cache_storage():
        calls.append('cache')

    monkeypatch.setattr(
        lifecycle,
        'ensure_reranker_ready',
        fake_ensure_reranker_ready,
    )
    monkeypatch.setattr(lifecycle, 'init_db', fake_init_db)
    monkeypatch.setattr(
        lifecycle,
        'init_session_schema',
        fake_init_session_schema,
    )
    monkeypatch.setattr(
        lifecycle,
        'ensure_api_key_storage',
        fake_ensure_api_key_storage,
    )
    monkeypatch.setattr(
        lifecycle,
        'ensure_usage_storage',
        fake_ensure_usage_storage,
    )
    monkeypatch.setattr(
        lifecycle,
        'ensure_query_cache_storage',
        fake_ensure_query_cache_storage,
    )

    await lifecycle.init()

    assert calls == [
        'reranker',
        'init_db',
        'session',
        'api_keys',
        'usage',
        'cache',
    ]
