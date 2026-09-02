import pytest

from lib import pubmed


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
@pytest.mark.parametrize(
    ('bound', 'expected'),
    (
        (20260902, '2026-09-02'),
        (20260231, '2026-02-28'),
        (20240231, '2024-02-29'),
        (20261231, '2026-12-31'),
    ),
)
async def test_pubmed_cutoff_uses_indexed_end_bound(
    monkeypatch,
    bound,
    expected,
):
    captured = {}

    async def fake_execute_query(sql, values, *, access_mode='auto'):
        captured['sql'] = sql
        captured['values'] = values
        captured['access_mode'] = access_mode
        return [{'cutoff_last_day': bound}]

    monkeypatch.setattr(pubmed, 'execute_query', fake_execute_query)

    result = await pubmed.get_pubmed_knowledge_cutoff_date()

    assert result == expected
    assert 'MAX(publish_date_end_bound)' in captured['sql']
    assert 'publish_date_end_bound <=' in captured['sql']
    assert 'make_date' not in captured['sql']
    assert captured['values'] == ()
    assert captured['access_mode'] == 'read'


@pytest.mark.anyio
async def test_pubmed_cutoff_returns_none_when_table_is_empty(monkeypatch):
    async def fake_execute_query(sql, values, *, access_mode='auto'):
        del sql, values, access_mode
        return [{'cutoff_last_day': None}]

    monkeypatch.setattr(pubmed, 'execute_query', fake_execute_query)

    assert await pubmed.get_pubmed_knowledge_cutoff_date() is None
