from dataclasses import replace
import pytest

import api.sitemaps as sitemaps
from lib.schema import table_name


ARXIV_TABLE = table_name('data_arxiv')


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_dataset_prefix_values_probe_short_circuits_truncated(monkeypatch):
    async def fake_get_max_digits(dataset):
        assert dataset.key == 'arxiv'
        return 10

    calls: list[str] = []

    async def fake_run_query(sql, values):
        del values
        calls.append(sql)
        if sql.startswith('SELECT 1 '):
            return [{}] * (sitemaps.MAX_URLS_PER_SITEMAP + 1)
        raise AssertionError(f'unexpected query: {sql}')

    monkeypatch.setattr(sitemaps, '_get_max_digits', fake_get_max_digits)
    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values, truncated = await sitemaps.dataset_prefix_values(
        sitemaps.DATASETS['arxiv'], '2411'
    )

    assert values == []
    assert truncated is True
    assert len(calls) == 1
    assert calls[0].startswith('SELECT 1 ')


@pytest.mark.anyio
async def test_dataset_prefix_values_probe_then_fetch(monkeypatch):
    async def fake_get_max_digits(dataset):
        assert dataset.key == 'arxiv'
        return 10

    calls: list[str] = []

    async def fake_run_query(sql, values):
        del values
        calls.append(sql)
        if sql.startswith('SELECT 1 '):
            return [{'exists_flag': 1}]
        if f'SELECT {ARXIV_TABLE}.id::text AS value' in sql:
            return [{'value': '2411.01830', 'lastmod': None}]
        raise AssertionError(f'unexpected query: {sql}')

    monkeypatch.setattr(sitemaps, '_get_max_digits', fake_get_max_digits)
    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values, truncated = await sitemaps.dataset_prefix_values(
        sitemaps.DATASETS['arxiv'], '2411.01830'
    )

    assert truncated is False
    assert values == [sitemaps.SitemapValue(value='2411.01830', lastmod=None)]
    assert len(calls) == 2
    assert calls[0].startswith('SELECT 1 ')
    assert f'SELECT {ARXIV_TABLE}.id::text AS value' in calls[1]


@pytest.mark.anyio
async def test_dataset_child_characters_probe_each_child(monkeypatch):
    dataset = replace(
        sitemaps.DATASETS['pubmed'],
        child_discovery_mode='probe_each_child',
        child_lastmod_probe_max_prefix_length=3,
    )

    async def fake_get_max_digits(input_dataset):
        assert input_dataset.key == 'pubmed'
        return 8

    calls: list[tuple[str, tuple]] = []

    async def fake_run_query(sql, values):
        calls.append((sql, tuple(values)))
        if not sql.startswith('SELECT MAX('):
            raise AssertionError(f'unexpected query: {sql}')
        prefix = values[0]
        if prefix == '10':
            return [{'lastmod': '2026-01-01'}]
        if prefix == '11':
            return [{'lastmod': '2026-01-02'}]
        return [{'lastmod': None}]

    monkeypatch.setattr(sitemaps, '_get_max_digits', fake_get_max_digits)
    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    children = await sitemaps.dataset_child_characters(dataset, '1')

    assert children == [
        sitemaps.SitemapChild(char='0', lastmod='2026-01-01'),
        sitemaps.SitemapChild(char='1', lastmod='2026-01-02'),
    ]
    assert calls
    assert all(sql.startswith('SELECT MAX(') for sql, _ in calls)
