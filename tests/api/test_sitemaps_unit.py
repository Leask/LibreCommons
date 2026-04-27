from types import SimpleNamespace

import pytest
from starlette.datastructures import URL

import api.sitemaps as sitemaps


pytestmark = pytest.mark.unit


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_base_url_prefers_api_public_root(monkeypatch):
    monkeypatch.setenv('API_PUBLIC_ROOT', 'https://commons.kalos.art/')
    request = SimpleNamespace(
        url=URL('http://127.0.0.1:3000/sitemap-index.xml'),
    )

    assert sitemaps.get_base_url(request) == 'https://commons.kalos.art'
    assert sitemaps.apply_base_url(
        request,
        'http://127.0.0.1:3000/sitemaps/static.xml',
    ) == 'https://commons.kalos.art/sitemaps/static.xml'


@pytest.mark.anyio
async def test_dataset_year_entries_use_min_max_span(monkeypatch):
    calls = []

    async def fake_run_query(sql, values):
        calls.append((sql, values))
        return [{'min_value': 20240100, 'max_value': 20250327}]

    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values = await sitemaps.dataset_year_entries(sitemaps.DATASETS['arxiv'])

    assert values == [
        sitemaps.SitemapBucket(value=2025, lastmod=None),
        sitemaps.SitemapBucket(value=2024, lastmod=None),
    ]
    assert len(calls) == 1
    assert 'MIN(commons.data_arxiv.publish_date)' in calls[0][0]
    assert 'MAX(commons.data_arxiv.publish_date)' in calls[0][0]


@pytest.mark.anyio
async def test_dataset_day_entries_allow_zero_day_range(monkeypatch):
    calls = []

    async def fake_run_query(sql, values):
        calls.append((sql, values))
        return [{'min_value': 20240000, 'max_value': 20241231}]

    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values = await sitemaps.dataset_day_entries(
        sitemaps.DATASETS['pubmed'],
        2024,
        0,
    )

    assert values[0] == sitemaps.SitemapBucket(value=31, lastmod=None)
    assert values[-1] == sitemaps.SitemapBucket(value=0, lastmod=None)
    assert len(calls) == 1
    assert calls[0][1] == [20240000, 20240099]


@pytest.mark.anyio
async def test_dataset_day_entries_allow_zero_day_range_for_arxiv(monkeypatch):
    calls = []

    async def fake_run_query(sql, values):
        calls.append((sql, values))
        return [{'min_value': 20241100, 'max_value': 20241127}]

    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values = await sitemaps.dataset_day_entries(
        sitemaps.DATASETS['arxiv'],
        2024,
        11,
    )

    assert values[0] == sitemaps.SitemapBucket(value=27, lastmod=None)
    assert values[-1] == sitemaps.SitemapBucket(value=0, lastmod=None)
    assert len(calls) == 1
    assert calls[0][1] == [20241100, 20241199]


@pytest.mark.anyio
async def test_dataset_day_page_count_uses_pubmed_exact_day_range(monkeypatch):
    calls = []

    async def fake_run_query(sql, values):
        calls.append((sql, values))
        return [{'doc_count': 60001}]

    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    doc_count = await sitemaps.dataset_day_page_count(
        sitemaps.DATASETS['pubmed'],
        2025,
        5,
        16,
    )

    assert doc_count == 60001
    assert len(calls) == 1
    assert calls[0][1] == [20250516, 20250516]
    assert sitemaps.page_count_to_total_pages(doc_count) == 61


@pytest.mark.anyio
async def test_dataset_page_values_orders_and_paginates(monkeypatch):
    calls = []

    async def fake_run_query(sql, values):
        calls.append((sql, values))
        return [
            {'value': 'PMC1', 'lastmod': '2026-01-01'},
            {'value': 'PMC2', 'lastmod': '2026-01-02'},
        ]

    monkeypatch.setattr(sitemaps, '_run_query', fake_run_query)

    values = await sitemaps.dataset_page_values(
        sitemaps.DATASETS['pubmed'],
        2025,
        5,
        16,
        2,
    )

    assert values == [
        sitemaps.SitemapValue(value='PMC1', lastmod='2026-01-01'),
        sitemaps.SitemapValue(value='PMC2', lastmod='2026-01-02'),
    ]
    assert len(calls) == 1
    assert 'ORDER BY commons.data_pubmed.pmcid' in calls[0][0]
    assert calls[0][1] == [
        20250516,
        20250516,
        sitemaps.MAX_URLS_PER_SITEMAP,
        sitemaps.MAX_URLS_PER_SITEMAP,
    ]
